"""A resumed agent proves itself by its pane, because it reprints no banner."""

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest

from remote_agents.adapters.agents.registry import profile_trust_dialogs
from remote_agents.adapters.tmux.codec import ManagedPane
from remote_agents.adapters.tmux.gateway import TmuxInventory
from remote_agents.adapters.tmux.runtime import LaunchProfile, TerminalWaits, TmuxTerminal
from remote_agents.domain.conversations import ProviderConversationId
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.trust import TrustState
from remote_agents.ports.terminal import (
    FOLDER_UNAVAILABLE,
    NOT_AWAITING_TRUST,
    OWNERSHIP_LOST,
    WORKTREE_REMOVED,
    TerminalTargetMissing,
)

_EXECUTABLE = "/usr/bin/claude"
_PANES = Path(__file__).parents[3] / "fixtures" / "panes"


def _profile(marker: str | None, blockers: tuple[str, ...] = ()) -> LaunchProfile:
    return LaunchProfile(
        _EXECUTABLE, (_EXECUTABLE, "--resume", "x"), {}, marker, ("C-c",), blockers
    )


class Gateway:
    """A live pane whose capture is whatever a resumed agent happens to be drawing."""

    def __init__(
        self,
        session_id: SessionId,
        capture: str,
        intent_directory: Path,
        profile_id: ProfileId = ProfileId("claude"),
    ) -> None:
        self._session_id = session_id
        self._capture = capture
        self.intent_directory = intent_directory
        self.profile_id = profile_id

    async def inventory(self) -> TmuxInventory:
        return TmuxInventory(
            (
                ManagedPane(
                    f"ra-{self._session_id}",
                    "%1",
                    True,
                    self._session_id,
                    ProjectId("opaque-editor"),
                    self.profile_id,
                    100,
                    True,
                    False,
                ),
            ),
            (),
        )

    async def capture(self, _session_id: SessionId) -> str:
        return self._capture

    async def launch(self, *_args: object) -> None:
        return None


def test_a_profile_may_omit_a_marker_but_never_supply_an_empty_one() -> None:
    _profile(None)
    with pytest.raises(ValueError):
        _profile("")


async def _resume(tmp_path: Path, profile: LaunchProfile, capture: str):
    session_id = SessionId.new()
    project = tmp_path / "opaque-editor"
    project.mkdir()
    terminal = TmuxTerminal(
        Gateway(session_id, capture, tmp_path),
        {ProjectId("opaque-editor"): project},
        {},
        startup_timeout=0.2,
        resume_profile_factories={ProfileId("claude"): lambda _s, _c: profile},
        trust_dialogs=profile_trust_dialogs(),
        # Near-zero waits: this file asserts what the terminal *does* at each bound, never
        # how long the bound is. Two tests here took 3.01s each paying `decline` in real
        # wall-clock before the waits became injectable.
        #
        # **`decline` is small rather than zero, and that is a measured distinction.** At
        # exactly 0.0 the deadline expires before the poll loop can observe an agent that
        # exited on its own, so `test_an_answerable_agent_is_told_no_in_its_own_dialog` -- whose
        # whole subject is the agent running its own shutdown -- went red as the honest decline
        # turned into a kill. The window has to exist; it does not have to be three seconds.
        waits=TerminalWaits(
            remote_control_enable=0.0,
            remote_control_menu=0.0,
            remote_control_disable=0.0,
            trust_answer=0.0,
            decline=0.05,
        ),
    )
    return await terminal._launch_profile(
        session_id, ProjectId("opaque-editor"), ProfileId("claude"), profile
    )


async def _confirm(tmp_path: Path, profile: LaunchProfile, capture: str):
    """`confirm_ready` against the same fixed pane the resume helper uses."""
    session_id = SessionId.new()
    project = tmp_path / "opaque-editor"
    project.mkdir(exist_ok=True)
    terminal = TmuxTerminal(
        Gateway(session_id, capture, tmp_path),
        {ProjectId("opaque-editor"): project},
        {ProfileId("claude"): profile},
        startup_timeout=0.2,
        trust_dialogs=profile_trust_dialogs(),
        # Zero waits: this file asserts what the terminal *does* at each bound, never how
        # long the bound is. Two tests here took 3.01s each paying `decline` in real
        # wall-clock before the waits became injectable.
        waits=TerminalWaits(
            remote_control_enable=0.0,
            remote_control_menu=0.0,
            remote_control_disable=0.0,
            trust_answer=0.0,
            decline=0.05,
        ),
    )
    return await terminal.confirm_ready(session_id, ProfileId("claude"))


@pytest.mark.asyncio
async def test_a_recheck_reports_the_dialog_rather_than_a_bare_not_ready(tmp_path) -> None:
    """The recheck is what a late-observed dialog is corrected from, so it must say why.

    `refresh_readiness` and reconciliation both call this to decide whether a record that
    reads FAILED should be promoted. "not_ready" cannot distinguish an agent that is slow
    from one that is stopped on a question, and those two want opposite repairs -- wait, and
    ask the owner.
    """
    profile = _profile("Claude Code", ("Accessing workspace:",))

    observation = await _confirm(tmp_path, profile, "Claude Code\nAccessing workspace: /x\n")

    assert observation.awaiting_trust


@pytest.mark.asyncio
async def test_a_recheck_of_a_genuinely_slow_agent_is_still_a_bare_not_ready(tmp_path) -> None:
    profile = _profile("Claude Code", ("Accessing workspace:",))

    observation = await _confirm(tmp_path, profile, "still thinking\n")

    assert not observation.live
    assert not observation.awaiting_trust
    assert observation.detail == "not_ready"


@pytest.mark.asyncio
async def test_a_restored_conversation_is_ready_without_the_launch_banner(tmp_path) -> None:
    """The opaque-editor case: working pane, no banner anywhere, previously marked failed."""
    restored = "Running Stage 2 gate...\n  Task 2.1: Exported share target\n"
    assert "Claude Code" not in restored

    observation = await _resume(tmp_path, _profile(None), restored)

    assert observation.live
    assert observation.detail == ""


@pytest.mark.asyncio
async def test_a_blocker_answers_the_launch_instead_of_waiting_out_the_budget(tmp_path) -> None:
    """A blocker used to mean "keep waiting". It means "this is the answer" now.

    Dropping the marker still does not drop the evidence that says *not ready* -- what
    changed is what that evidence is worth. A blocker string is the agent saying it is
    stopped on a question, and no amount of further waiting changes that, so the budget was
    being spent to arrive at a conclusion the first capture already supported.
    """
    profile = _profile(None, ("Accessing workspace:",))

    observation = await _resume(tmp_path, profile, "Accessing workspace: /home/user\n")

    assert observation.awaiting_trust
    assert observation.live
    assert observation.detail == ""


@pytest.mark.asyncio
async def test_the_dialog_alone_answers_a_profile_that_may_be_asked(tmp_path) -> None:
    """A blocker is not the only evidence; the dialog itself counts, and for every profile.

    Since BL-052 no dialog wording is a blocker: claude's one blocker is its pre-trust line
    ("Accessing workspace:"), and this abbreviated dialog does not carry it. Classifying the
    capture is what recognises the dialog, and it reads the dialog the profile's own vertical
    declares — the same declaration the answering path uses, so what is noticed and what can be
    answered cannot disagree.

    Driven from `_DIALOG` rather than a second copy inline. It *was* a copy, and it went stale
    the day claude's identifier stopped being its affirmative: the shared fixture beside it was
    updated and this one was not, so the test failed while the behaviour it names was correct.
    """
    profile = _profile(None, ())

    observation = await _resume(tmp_path, profile, _DIALOG)

    assert observation.awaiting_trust
    assert observation.live


@pytest.mark.asyncio
async def test_an_ordinary_ready_pane_is_not_awaiting_trust(tmp_path) -> None:
    observation = await _resume(tmp_path, _profile(None), "Running Stage 2 gate...\n")

    assert observation.live
    assert not observation.awaiting_trust


@pytest.mark.asyncio
async def test_a_launched_profile_that_never_shows_its_banner_is_still_a_timeout(
    tmp_path,
) -> None:
    """The new early return must not swallow the ordinary failure it sits beside."""
    observation = await _resume(tmp_path, _profile("Claude Code"), "some other output\n")

    assert not observation.live
    assert not observation.awaiting_trust
    assert observation.detail == "startup_timeout"


@pytest.mark.asyncio
async def test_a_launched_profile_still_has_to_show_its_banner(tmp_path) -> None:
    """Fresh launches keep the stronger evidence; only resume was unable to give it."""
    observation = await _resume(tmp_path, _profile("Claude Code"), "some other output\n")

    assert not observation.live
    assert observation.detail == "startup_timeout"


class _DeclineGateway(Gateway):
    """Records what the decline sent, and can let the pane die on cue."""

    def __init__(
        self,
        session_id: SessionId,
        capture: str,
        intent_directory: Path,
        profile_id: ProfileId = ProfileId("claude"),
    ) -> None:
        super().__init__(session_id, capture, intent_directory, profile_id)
        self.sent: list[tuple[str, ...]] = []
        self.destroyed: list[SessionId] = []
        self.live = True
        self.dies_after_keys = False
        #: The screen once a movement key has gone in, for a dialog whose answer is a row away:
        #: the trust answer confirms only onto a screen showing the cursor there.
        self.after_movement: str | None = None

    async def inventory(self) -> TmuxInventory:
        full = await super().inventory()
        if self.live:
            return full
        return TmuxInventory((), ())

    async def send_keys(self, session_id: SessionId, keys: tuple[str, ...]) -> None:
        del session_id
        self.sent.append(keys)
        if self.dies_after_keys:
            self.live = False

    async def send_keys_when(self, session_id, keys, allowed, *, between=None):
        """The real gateway's contract, on this fake's one screen: refused unless `allowed`
        accepts it, and a movement redraws it to `after_movement` when one is given."""
        del between
        if not allowed(self._capture):
            return self._capture
        await self.send_keys(session_id, keys)
        if keys != ("Enter",) and self.after_movement is not None:
            self._capture = self.after_movement
        return None

    async def destroy(self, session_id: SessionId) -> None:
        self.destroyed.append(session_id)
        self.live = False


_CODEX_DIALOG = (
    "  Folder access\n"
    "  /home/user/dev/example\n"
    "  Trust this folder? Codex can read, edit, and run files here.\n"
    "\u203a 1. Trust and continue\n"
    "  2. Back to Agent Command Center\n"
)

_CODEX_DIALOG_ON_BACK = _CODEX_DIALOG.replace(
    "\u203a 1. Trust and continue\n  2. Back", "  1. Trust and continue\n\u203a 2. Back"
)

#: Claude's dialog, abbreviated — but no longer abbreviated past its own identifier.
#:
#: This dropped `Quick safety check`, the sentence the real dialog opens with, because until
#: 2026-09-09 nothing read it: claude identified its dialog by its affirmative. That made the
#: classifier's "three markers" two, so a screen carrying the question and the answer — a file
#: of this project's own fixtures, displayed in a pane — satisfied all three checks at once.
#: The identifier is now a marker of its own, and a fixture trimmed past it is no longer the
#: screen the parser sees. Kept as an abbreviation rather than a full capture because what this
#: file drives is the *route*; the verbatim 2.1.263 layout lives in
#: `tests/unit/adapters/tmux/test_trust.py`.
_DIALOG = (
    "Quick safety check: Is this a project you created or one you trust?\n"
    "\n"
    "❯ No, exit\n"
    "  Yes, I trust this folder\n"
)


def _decline_terminal(
    tmp_path: Path,
    profile_id: str,
    capture: str,
    *,
    blockers: tuple[str, ...] = (),
    **flags: object,
):
    session_id = SessionId.new()
    project = tmp_path / "opaque-editor"
    project.mkdir(exist_ok=True)
    gateway = _DeclineGateway(session_id, capture, tmp_path, ProfileId(profile_id))
    for name, value in flags.items():
        setattr(gateway, name, value)
    # No dialog wording is a blocker (BL-052): every profile's dialog is recognised by the
    # classifier, from `trust_dialogs` below, exactly as in production. A test that needs a
    # blocker passes one, and says why.
    terminal = TmuxTerminal(
        gateway,
        {ProjectId("opaque-editor"): project},
        {ProfileId(profile_id): _profile("Claude Code", blockers)},
        startup_timeout=0.2,
        trust_dialogs=profile_trust_dialogs(),
        # Zero waits: this file asserts what the terminal *does* at each bound, never how
        # long the bound is. Two tests here took 3.01s each paying `decline` in real
        # wall-clock before the waits became injectable.
        waits=TerminalWaits(
            remote_control_enable=0.0,
            remote_control_menu=0.0,
            remote_control_disable=0.0,
            trust_answer=0.0,
            decline=0.05,
        ),
    )
    return terminal, gateway, session_id


@pytest.mark.asyncio
async def test_an_answerable_agent_is_told_no_in_its_own_dialog(tmp_path) -> None:
    """The honest decline: the agent exits itself, so its own shutdown runs."""
    terminal, gateway, session_id = _decline_terminal(
        tmp_path, "claude", _DIALOG, dies_after_keys=True
    )

    observation = await terminal.decline_trust(session_id)

    assert gateway.sent == [("Enter",)], "the cursor already rests on the negative option"
    assert not observation.live
    assert gateway.destroyed == [session_id], "cleanup still removes the dead pane"


@pytest.mark.asyncio
async def test_an_agent_that_takes_the_keys_and_stays_is_killed_anyway(tmp_path) -> None:
    """Bounded, then unconditional. The owner asked for the session to be gone."""
    terminal, gateway, session_id = _decline_terminal(
        tmp_path, "claude", _DIALOG, dies_after_keys=False
    )

    observation = await terminal.decline_trust(session_id)

    assert gateway.sent == [("Enter",)]
    assert gateway.destroyed == [session_id]
    assert not observation.live


@pytest.mark.asyncio
async def test_codex_is_told_no_in_its_own_dialog_now_that_it_declares_one(tmp_path) -> None:
    """**This assertion is inverted from what it was, and the inversion is the feature.**

    It read "codex is not in TRUST_ANSWERABLE, so no key is typed into a dialog nobody
    parsed", and that was true of a hand-written frozenset naming claude. codex declares its
    dialog now, so it is told *no* in its own words: its cursor rests on the affirmative, so
    the decline walks one row down and confirms — the mirror of claude's, which is exactly why
    a fixed key sequence could never have served both.
    """
    terminal, gateway, session_id = _decline_terminal(
        tmp_path, "codex", _CODEX_DIALOG, after_movement=_CODEX_DIALOG_ON_BACK
    )

    observation = await terminal.decline_trust(session_id)

    # Two sends since the 2026-10-05 trust guard: the movement, then `Enter` only once the
    # cursor is seen on the negative row.
    assert gateway.sent == [("Down",), ("Enter",)], (
        "codex rests its cursor on 'Trust and continue', so declining is one row down from it"
    )
    assert gateway.destroyed == [session_id]
    assert not observation.live


@pytest.mark.asyncio
async def test_answering_yes_presses_nothing_for_a_profile_that_declares_no_dialog(
    tmp_path,
) -> None:
    """The single authority, on the *answer* path, against a real terminal.

    `SessionService.answer_trust` used to refuse a non-Claude profile itself, against a
    hand-written list. It does not any more — the list is gone and the terminal's injected
    declarations are the whole of the bound — so this is where "widening it did not delete it"
    has to be proved. An agent with no declared dialog gets `UNKNOWN` and, the part that
    matters, **no keys at all**: a Trust press on such a session must not put an Enter into a
    live prompt.

    Mutation-checked, and the two results are worth keeping apart. Making the lookup fall back
    to **codex's** declaration — the one the capture here actually matches — turns this red, so
    the refusal is what the test pins. Making it fall back to *claude's* leaves it green, and
    that is not a hole: `identifies_by` refuses a codex screen read with claude's declaration on
    its own. Two independent refusals, and this test is about the first.
    """
    terminal, gateway, session_id = _decline_terminal(tmp_path, "opencode", _CODEX_DIALOG)

    answered = await terminal.answer_trust(session_id)

    assert not answered.pressed, "no dialog is declared for this profile, so nothing is sent"
    assert answered.observed is TrustState.UNKNOWN
    assert gateway.sent == [], "a key was typed into an agent that declares no dialog"


@pytest.mark.asyncio
async def test_a_profile_that_declares_no_dialog_has_its_pane_killed(tmp_path) -> None:
    """The case the test above used to stand in for, driven by an agent that really is silent.

    `opencode` raises no folder-trust question on any host measured, so its vertical declares
    none — and nothing is typed into a pane whose screen this project has no declaration for.
    The session still ends: declining needs no ability to read the screen, because saying *no*
    ends a session that never started. What differs is only how the pane goes.

    **A hypothetical profile, stated as one.** Since BL-052 the only readiness blocker is
    claude's pre-trust line, and claude declares a dialog, so no production profile reaches
    `decline_trust` with no dialog to read. The branch stays as a defence, and this gives
    opencode a blocker of its own so the branch can be driven at all.
    """
    terminal, gateway, session_id = _decline_terminal(
        tmp_path, "opencode", _CODEX_DIALOG, blockers=("Trust this folder?",)
    )

    observation = await terminal.decline_trust(session_id)

    assert gateway.sent == [], "a key was typed into a pane with no declared dialog to read"
    assert gateway.destroyed == [session_id]
    assert not observation.live


@pytest.mark.asyncio
async def test_an_unreadable_dialog_falls_through_to_the_kill_rather_than_guessing(
    tmp_path,
) -> None:
    """`plan_trust_keys` fails closed; the decline must not stop there.

    Refusing to press a key is right. Refusing to end the session the owner just declined is
    not -- so an unplannable dialog takes the kill route instead of leaving the pane up.
    """
    unreadable = _DIALOG.replace("❯", " ")  # the dialog is up; the cursor was lost
    terminal, gateway, session_id = _decline_terminal(tmp_path, "claude", unreadable)

    observation = await terminal.decline_trust(session_id)

    assert gateway.sent == [], "a screen this cannot read gets no keypress"
    assert gateway.destroyed == [session_id], "but the session the owner declined still ends"
    assert not observation.live


@pytest.mark.asyncio
async def test_a_pane_that_is_already_gone_reports_unreachable(tmp_path) -> None:
    """DEC-017's distinction: the record still ends, but this call does not claim it did."""
    terminal, gateway, session_id = _decline_terminal(tmp_path, "claude", _DIALOG, live=False)

    observation = await terminal.decline_trust(session_id)

    assert observation.detail == OWNERSHIP_LOST
    assert gateway.sent == []
    assert gateway.destroyed == []


@pytest.mark.asyncio
async def test_a_pane_that_is_no_longer_asking_is_refused_rather_than_killed(tmp_path) -> None:
    """The stale-record race, and the reason the unconfirmed kill is safe at all.

    A stored record can read UNTRUSTED while the pane has already been answered — at the
    keyboard, or from the other surface — because nothing reports that back and only a later
    observation notices. A decline arriving in that window finds a live pane running real
    work. Without this refusal it would plan no keys (there is no dialog to plan for) and
    fall through to an unconditional kill: an agent destroyed mid-edit, unconfirmed, on a
    button whose whole justification is that the session holds nothing.
    """
    working = "● Editing src/thing.py\n  42 lines changed\n"
    terminal, gateway, session_id = _decline_terminal(tmp_path, "claude", working)

    observation = await terminal.decline_trust(session_id)

    assert observation.detail == NOT_AWAITING_TRUST
    assert observation.live, "the session is untouched and still running"
    assert gateway.sent == []
    assert gateway.destroyed == [], "nothing was killed"


@pytest.mark.asyncio
async def test_a_codex_pane_that_is_no_longer_asking_is_refused_too(tmp_path) -> None:
    """The parity claim, asserted rather than read off a shared code path.

    Each profile reaches `_is_awaiting_trust` through the classifier with its own declared
    dialog, and claude also through its pre-trust line, so "both families are protected" is a
    claim about two declarations meeting the same guard. One test on claude does not establish
    it.
    """
    working = "> Running tests\n  14 passed\n"
    terminal, gateway, session_id = _decline_terminal(tmp_path, "codex", working)

    observation = await terminal.decline_trust(session_id)

    assert observation.detail == NOT_AWAITING_TRUST
    assert gateway.sent == []
    assert gateway.destroyed == []


#: codex's dialog with its cursor glyph removed -- every classifier marker present, so
#: `classify_trust_capture` says AWAITING, and no `›` for `plan_trust_keys` to count rows
#: from, so it fails closed. The screen a parser can *recognise* and cannot *read*.
_CODEX_DIALOG_WITHOUT_A_CURSOR = (
    "  Folder access\n"
    "  /home/user/dev/example\n"
    "  Trust this folder? Codex can read, edit, and run files here.\n"
    "  1. Trust and continue\n"
    "  2. Back to Agent Command Center\n"
)


@pytest.mark.asyncio
async def test_a_press_that_read_nothing_is_distinguishable_from_one_that_worked(
    tmp_path,
) -> None:
    """Failing closed is right; reporting it as success is not (BL-053's second finding).

    `answer_trust` has three refusal paths -- no dialog declared, the dialog gone, and
    `plan_trust_keys` failing closed on a layout it cannot read -- and every one of them
    returned `TrustState.UNKNOWN`, which is *also* what the success path returns, because
    answering clears the dialog and the capture taken afterwards no longer matches. So the
    caller could not tell "I pressed the key and it worked" from "I pressed nothing at all",
    and the bot told the owner **Trusted. The agent can continue** for a session whose pane it
    had refused to touch -- after burning the one-shot token that would have let them retry.

    The pane state is not the defect. `TrustState` has exactly two members on purpose
    (`classify_trust_capture`: there is nothing in a capture that separates "answered a moment
    ago" from "never asked", and inventing a third from an absence is what DEC-009 forbids).
    What was missing is a different fact entirely -- *did this call send a key* -- which the
    terminal knows for certain and was throwing away.
    """
    refusing, refusing_gateway, refusing_id = _decline_terminal(
        tmp_path, "codex", _CODEX_DIALOG_WITHOUT_A_CURSOR
    )
    working, working_gateway, working_id = _decline_terminal(tmp_path, "codex", _CODEX_DIALOG)

    refused = await refusing.answer_trust(refusing_id)
    worked = await working.answer_trust(working_id)

    assert refusing_gateway.sent == [], (
        "the layout could not be read, so nothing may be typed into the pane"
    )
    assert working_gateway.sent == [("Enter",)], (
        "the readable dialog rests its cursor on the affirmative, so one Enter answers it"
    )
    assert not refused.pressed, "no key was sent, and the answer has to say so"
    assert worked.pressed, "a key was sent"
    assert refused != worked, (
        "a refusal to press and a successful press must not be the same value -- that "
        "equality is what let the surface report a refusal as 'Trusted'"
    )


@pytest.mark.asyncio
async def test_a_pane_that_dies_after_taking_the_keys_still_reports_that_they_were_sent(
    tmp_path,
) -> None:
    """The window `TrustAnswer` was built for, and which it fell through until now.

    `TerminalTargetMissing` is ordinary evidence of an ended session rather than a fault, and
    letting it unwind out of `answer_trust` threw away the one fact this type exists to carry
    -- on the single path where the owner's press really did land. The token is claimed before
    the terminal call, so what they got was a spent one-shot, a cleared spinner and no words.

    The decline path has had a gateway that dies after its keys since it was written
    (`_DeclineGateway.dies_after_keys`); the accept path had no equivalent. This is it.
    """

    class _DiesAfterAnswering(_DeclineGateway):
        async def capture(self, session_id: SessionId) -> str:
            if self.sent:
                raise TerminalTargetMissing(f"ra-{session_id}")
            return await super().capture(session_id)

    session_id = SessionId.new()
    project = tmp_path / "opaque-editor"
    project.mkdir(exist_ok=True)
    gateway = _DiesAfterAnswering(session_id, _CODEX_DIALOG, tmp_path, ProfileId("codex"))
    terminal = TmuxTerminal(
        gateway,
        {ProjectId("opaque-editor"): project},
        {ProfileId("codex"): _profile("Claude Code", ())},
        startup_timeout=0.2,
        trust_dialogs=profile_trust_dialogs(),
    )

    answered = await terminal.answer_trust(session_id)

    assert gateway.sent == [("Enter",)], "the dialog was readable, so the keys did go out"
    assert answered.pressed, (
        "the keys were sent before the pane went away; reporting otherwise loses the one fact "
        "the owner needs, on the path where their press actually worked"
    )
    assert answered.observed is TrustState.UNKNOWN, "nothing can be read off a pane that is gone"


@pytest.mark.asyncio
async def test_a_pane_gone_before_the_keys_reports_that_nothing_was_sent(tmp_path) -> None:
    """The other side of the same catch, which must not get the same answer.

    `send-keys` against a target tmux cannot resolve delivers nothing -- a missing pane is not
    a pane that received a keystroke -- so this reports `pressed=False`. Getting these two
    windows the same way round would be the guess `TrustAnswer` exists to stop.
    """

    class _GoneBeforeTheKeys(_DeclineGateway):
        async def send_keys(self, session_id: SessionId, keys: tuple[str, ...]) -> None:
            del keys
            raise TerminalTargetMissing(f"ra-{session_id}")

    session_id = SessionId.new()
    project = tmp_path / "opaque-editor"
    project.mkdir(exist_ok=True)
    gateway = _GoneBeforeTheKeys(session_id, _CODEX_DIALOG, tmp_path, ProfileId("codex"))
    terminal = TmuxTerminal(
        gateway,
        {ProjectId("opaque-editor"): project},
        {ProfileId("codex"): _profile("Claude Code", ())},
        startup_timeout=0.2,
        trust_dialogs=profile_trust_dialogs(),
    )

    answered = await terminal.answer_trust(session_id)

    assert gateway.sent == [], "nothing was delivered"
    assert not answered.pressed
    assert answered.observed is TrustState.UNKNOWN


@pytest.mark.asyncio
async def test_a_read_of_a_vanished_pane_answers_in_the_read_methods_own_vocabulary(
    tmp_path,
) -> None:
    """`trust_state` is a read and returns a `TrustState`. Nothing may make it return the other.

    This exists because it happened. `trust_state` and `answer_trust` open with the same two
    lines, so a guard written for the second landed in the first, and `trust_state` began
    returning `TrustAnswer(pressed=False, ...)`. Nothing failed: there is no type checker in
    this project's dev group, and ruff's rules cannot see a wrong return type. The live effect
    was a hidden Trust button -- `trust_available` compares `observed is TrustState.AWAITING`,
    which a dataclass is not -- so the row disappeared by accident while looking like policy.

    Asserting the type rather than only the value is the point: the old bug's *value* was
    falsy in the right direction, and that is exactly why nothing noticed.
    """

    class _Vanished(_DeclineGateway):
        async def capture(self, session_id: SessionId) -> str:
            raise TerminalTargetMissing(f"ra-{session_id}")

    session_id = SessionId.new()
    project = tmp_path / "opaque-editor"
    project.mkdir(exist_ok=True)
    gateway = _Vanished(session_id, _CODEX_DIALOG, tmp_path, ProfileId("codex"))
    terminal = TmuxTerminal(
        gateway,
        {ProjectId("opaque-editor"): project},
        {ProfileId("codex"): _profile("Claude Code", ())},
        startup_timeout=0.2,
        trust_dialogs=profile_trust_dialogs(),
    )

    state = await terminal.trust_state(session_id)

    assert isinstance(state, TrustState), (
        f"trust_state must answer in TrustState, not {type(state).__name__} -- "
        "TerminalPort.trust_state says so and trust_available depends on it"
    )
    assert state is TrustState.UNKNOWN, "a pane that is gone is not a pane that is asking"


@pytest.mark.asyncio
async def test_a_pane_gone_before_the_first_read_reports_that_nothing_was_sent(tmp_path) -> None:
    """The third of `answer_trust`'s windows, and the one its guard originally missed.

    Its docstring claims three `try` blocks; for one revision the code had two, because this
    one had been spliced into `trust_state` instead. The owner's cost was the same as the
    other two windows: the token is claimed before the terminal call, so an escaping
    exception left a spent one-shot, a cleared spinner and no words.
    """

    class _Vanished(_DeclineGateway):
        async def capture(self, session_id: SessionId) -> str:
            raise TerminalTargetMissing(f"ra-{session_id}")

    session_id = SessionId.new()
    project = tmp_path / "opaque-editor"
    project.mkdir(exist_ok=True)
    gateway = _Vanished(session_id, _CODEX_DIALOG, tmp_path, ProfileId("codex"))
    terminal = TmuxTerminal(
        gateway,
        {ProjectId("opaque-editor"): project},
        {ProfileId("codex"): _profile("Claude Code", ())},
        startup_timeout=0.2,
        trust_dialogs=profile_trust_dialogs(),
    )

    answered = await terminal.answer_trust(session_id)

    assert gateway.sent == [], "there was no pane to send anything to"
    assert not answered.pressed
    assert answered.observed is TrustState.UNKNOWN


class _CountingGateway(Gateway):
    """Counts pane creations, so a refused launch can be shown to have made none."""

    def __init__(self, session_id: SessionId, intent_directory: Path) -> None:
        super().__init__(session_id, "Claude Code\n", intent_directory)
        self.launched = 0

    async def launch(self, *_args: object) -> None:
        self.launched += 1


def _folder_terminal(gateway: Gateway, folder_for) -> TmuxTerminal:
    return TmuxTerminal(
        gateway,
        # A mapping that names a real folder, so a terminal that read it instead of the lookup
        # would launch there -- the fall-back this file exists to refuse.
        {ProjectId("opaque-editor"): gateway.intent_directory},
        {ProfileId("claude"): _profile("Claude Code")},
        startup_timeout=0.2,
        folder_for=folder_for,
    )


@pytest.mark.asyncio
async def test_a_session_with_no_folder_is_refused_as_worktree_removed(tmp_path) -> None:
    """The lookup said the session's worktree is gone: no intent, no pane, a named refusal."""
    session_id = SessionId.new()
    gateway = _CountingGateway(session_id, tmp_path)

    async def no_folder(_session: SessionId, _project: ProjectId) -> Path | None:
        return None

    terminal = _folder_terminal(gateway, no_folder)
    observation = await terminal.launch(session_id, ProjectId("opaque-editor"), ProfileId("claude"))

    assert not observation.live
    assert observation.detail == WORKTREE_REMOVED
    assert gateway.launched == 0
    assert not (tmp_path / f"{session_id}.json").exists()


@pytest.mark.asyncio
async def test_a_resume_with_no_folder_is_refused_the_same_way(tmp_path) -> None:
    session_id = SessionId.new()
    gateway = _CountingGateway(session_id, tmp_path)

    async def no_folder(_session: SessionId, _project: ProjectId) -> Path | None:
        return None

    terminal = TmuxTerminal(
        gateway,
        {ProjectId("opaque-editor"): tmp_path},
        {},
        startup_timeout=0.2,
        resume_profile_factories={ProfileId("claude"): lambda _s, _c: _profile(None)},
        folder_for=no_folder,
    )
    observation = await terminal.resume(
        session_id, ProjectId("opaque-editor"), ProfileId("claude"), ProviderConversationId("c")
    )

    assert observation.detail == WORKTREE_REMOVED
    assert gateway.launched == 0


@pytest.mark.asyncio
async def test_the_intent_cwd_is_the_folder_the_lookup_answers(tmp_path) -> None:
    session_id = SessionId.new()
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    gateway = _CountingGateway(session_id, tmp_path)
    asked: list[tuple[SessionId, ProjectId]] = []

    async def bound(session: SessionId, project: ProjectId) -> Path | None:
        asked.append((session, project))
        return worktree

    terminal = _folder_terminal(gateway, bound)
    await terminal.launch(session_id, ProjectId("opaque-editor"), ProfileId("claude"))

    intent = json.loads((tmp_path / f"{session_id}.json").read_text(encoding="utf-8"))
    assert intent["cwd"] == str(worktree.resolve())
    assert asked == [(session_id, ProjectId("opaque-editor"))]


@pytest.mark.asyncio
async def test_an_unknown_project_from_the_lookup_is_a_folder_unavailable_refusal(
    tmp_path,
) -> None:
    session_id = SessionId.new()
    gateway = _CountingGateway(session_id, tmp_path)

    async def unknown(_session: SessionId, project: ProjectId) -> Path | None:
        raise KeyError(project)

    terminal = _folder_terminal(gateway, unknown)
    observation = await terminal.launch(session_id, ProjectId("opaque-editor"), ProfileId("claude"))

    assert observation.detail == FOLDER_UNAVAILABLE
    assert gateway.launched == 0


@pytest.mark.asyncio
async def test_a_folder_lookup_that_fails_refuses_the_launch_with_no_pane(tmp_path) -> None:
    """The lookup reads the domain store; a locked read refuses, never escapes past a record
    left STARTING."""
    import sqlite3

    session_id = SessionId.new()
    gateway = _CountingGateway(session_id, tmp_path)

    async def locked(_session: SessionId, _project: ProjectId) -> Path | None:
        raise sqlite3.OperationalError("database is locked")

    terminal = _folder_terminal(gateway, locked)
    observation = await terminal.launch(session_id, ProjectId("opaque-editor"), ProfileId("claude"))

    assert observation.detail == "invalid_intent"
    assert gateway.launched == 0


class _SlowToDraw(Gateway):
    """A resumed agent whose pane is live and blank for a while, then shows what it draws."""

    def __init__(self, session_id: SessionId, tmp_path: Path, blank_for: float, then: str) -> None:
        super().__init__(session_id, then, tmp_path)
        self._draws_at = asyncio.get_running_loop().time() + blank_for

    async def capture(self, _session_id: SessionId) -> str:
        return self._capture if asyncio.get_running_loop().time() >= self._draws_at else "\n\n"


async def _settled(tmp_path: Path, *, blank_for: float, budget: float, then: str):
    """What a resume is reported as when its wait for a trust question is 0.05 s."""
    session_id = SessionId.new()
    terminal = TmuxTerminal(
        _SlowToDraw(session_id, tmp_path, blank_for, then),
        {},
        {},
        startup_timeout=budget,
        trust_dialogs=profile_trust_dialogs(),
    )
    profile = replace(_profile(None), trust_settle_seconds=0.05)
    began = asyncio.get_running_loop().time()
    settled = await terminal._settle_readiness(session_id, ProfileId("claude"), profile)
    return settled, asyncio.get_running_loop().time() - began


async def test_a_resume_waits_for_the_question_from_its_first_drawing(tmp_path: Path) -> None:
    """A busy host starts an agent slowly: Pi's question came after the wait, 12 times of 12."""
    question = (_PANES / "claude" / "dialog_trust.txt").read_text(encoding="utf-8")

    settled, _ = await _settled(tmp_path, blank_for=0.3, budget=5.0, then=question)

    assert settled.live and settled.awaiting_trust


async def test_a_resume_that_draws_no_question_is_ready_soon_after(tmp_path: Path) -> None:
    settled, took = await _settled(tmp_path, blank_for=0.1, budget=5.0, then="> ")

    assert settled.live and not settled.awaiting_trust
    assert took < 2.0, "it waited for the whole budget"


async def test_a_resume_that_draws_nothing_is_never_failed_for_it(tmp_path: Path) -> None:
    settled, took = await _settled(tmp_path, blank_for=60.0, budget=0.3, then="")

    assert settled.live and not settled.awaiting_trust
    assert took >= 0.3
