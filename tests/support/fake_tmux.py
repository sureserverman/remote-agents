"""In-memory terminal adapter for harmless end-to-end lifecycle tests."""

from __future__ import annotations

from datetime import UTC, datetime

from remote_agents.adapters.tmux.codec import attach_command
from remote_agents.domain.conversations import ProviderConversationId
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.remote_control import RemoteControlState
from remote_agents.domain.trust import TrustState
from remote_agents.ports.terminal import (
    PaneLook,
    PromptDelivery,
    PromptOutcome,
    PromptReason,
    RemoteControlRefusal,
    RemoteControlRefused,
    TerminalObservation,
    TrustAnswer,
)


class FakeTerminal:
    """Model only the terminal observations the core application is allowed to use."""

    def __init__(self) -> None:
        self._observations: dict[SessionId, TerminalObservation] = {}
        #: Queued answers for `trust_state`, consumed one per call. A list rather than a
        #: single value so a test can drive the sequence a real pane produces -- AWAITING
        #: before the answer, UNKNOWN after it -- which is the only way to assert that a
        #: surface stopped offering the row once the question was gone.
        #: What the next `remote_control_state` read reports, armed the same way and for the
        #: same reason: a confirmation naming a direction is only testable against a pane
        #: whose reading the test chose.
        self.remote_control_states: list[RemoteControlState] = []
        #: When set, the next `remote_control` press is refused with this reason (BL-109).
        self.remote_control_refusal: RemoteControlRefusal | None = None
        self.trust_states: list[TrustState] = []
        self.owner_dialogs: dict[str, str] = {}
        self.trust_answers = 0
        self.trust_declines = 0
        #: Every launch this terminal was asked for, as (profile, remote_control) in order.
        #: The pair rather than the flag alone: what needs asserting is that the *right*
        #: agent got it, and a list of bare booleans cannot say which launch each came from.
        self.launched_remote_control: list[tuple[ProfileId, bool]] = []
        #: Every launch's model default, as (profile, model, effort) in order, recorded only
        #: for launches (not resumes) as `launched_remote_control` is.
        self.launched_model_defaults: list[tuple[ProfileId, str | None, str | None]] = []
        #: Every relayed message, as (session, text), and the deliveries to answer them with.
        self.prompts: list[tuple[SessionId, str]] = []
        #: What `server_started_at` answers: None models a host that lost its tmux server, and a
        #: time after a session's creation models a server restarted since.
        self.server_started: datetime | None = datetime(2000, 1, 1, tzinfo=UTC)
        self.prompt_deliveries: list[PromptDelivery] = []
        self.binding_lines: list[tuple[SessionId, str]] = []

    async def server_started_at(self) -> datetime | None:
        return self.server_started

    async def managed_process_roots(self, profile_id=None) -> tuple[int, ...]:
        return ()

    async def launch(
        self,
        session_id: SessionId,
        project_id: ProjectId,
        profile_id: ProfileId,
        *,
        remote_control: bool = False,
        record_launch: bool = True,
        permissions: PermissionPreset | None = None,
        model: str | None = None,
        effort: str | None = None,
    ) -> TerminalObservation:
        """Create a live fake session without running a process.

        Ownership is recorded because the real adapter reports it and the application
        checks it: `SessionService.copy_attach` refuses a pane whose project or profile
        disagrees with the record. A fake that dropped these fields modelled a terminal
        whose panes have no owner, and made that refusal unreachable in tests.

        `remote_control` is *recorded* rather than acted on. There is no argv here to carry
        a flag, so the only thing a test can check is what the application asked for -- and
        a fake that accepted the argument and dropped it would leave every assertion about
        the launch-time read passing against a caller that never made it.

        **`record_launch` is what separates a launch from a resume.** `resume` delegates to
        this method for the observation, and it passes False for a flag it was never given --
        so recording unconditionally here would file every resume as a launch that asked for
        nothing. A test asserting `[(claude, True)]` would then fail for a reason that has
        nothing to do with launching, and one asserting `[(claude, False)]` could pass on an
        entry a resume supplied. Found by the Stage 4 gate's evaluator.
        """
        if record_launch:
            self.launched_remote_control.append((profile_id, remote_control))
            self.launched_model_defaults.append((profile_id, model, effort))
        observation = TerminalObservation(
            session_id,
            live=True,
            preserved=False,
            project_id=project_id,
            profile_id=profile_id,
            # A launched pane is in its own session's window, which is what the real adapter
            # reports and what `copy_attach` builds the owner's command from (DEC-039). Left
            # `None`, the fake modelled a terminal that cannot say where a pane is being
            # shown, so no fake-backed test could reach the host-following branch at all —
            # the same gap `graceful_stop` records below for project and profile.
            host_session=f"ra-{session_id}",
        )
        self._observations[session_id] = observation
        return observation

    async def resume(
        self,
        session_id: SessionId,
        project_id: ProjectId,
        profile_id: ProfileId,
        source_id: ProviderConversationId,
        *,
        remote_control: bool = False,
        permissions: PermissionPreset | None = None,
    ) -> TerminalObservation:
        """Model a trusted provider selection without accepting Telegram arguments."""
        del source_id, remote_control
        # Not recorded as a launch: what a resume says is the terminal's own to add, and filing it
        # under `launched_remote_control` would answer a question about launches with an
        # event that is not one.
        return await self.launch(session_id, project_id, profile_id, record_launch=False)

    async def inspect(self, session_id: SessionId) -> TerminalObservation | None:
        """Return the current fake terminal observation, if it remains managed."""
        return self._observations.get(session_id)

    async def shows_dialog(self, session_id: SessionId) -> bool | None:
        del session_id
        return None

    async def reopen(
        self, session_id: SessionId, project_id: ProjectId, profile_id: ProfileId
    ) -> TerminalObservation:
        del project_id, profile_id
        return TerminalObservation(session_id, live=False, preserved=False, detail="invalid_intent")

    async def pane_idle(self, session_id: SessionId) -> bool:
        observation = await self.inspect(session_id)
        return observation is not None and observation.live

    async def pane_idle_after_turn(self, session_id: SessionId, turn_ended_at: datetime) -> bool:
        del turn_ended_at
        return await self.pane_idle(session_id)

    async def pane_look(self, session_id: SessionId) -> PaneLook | None:
        """As `pane_idle`, a live pane reads idle; its screen is empty, a fake drawing none."""
        return PaneLook("idle", "") if await self.pane_idle(session_id) else None

    async def copy_attach(self, session_id: SessionId) -> str | None:
        """Follow the host, as the real adapter does — a fake that did not would model away
        the one thing DEC-039 changed about this command."""
        observation = await self.inspect(session_id)
        if observation is None or not (observation.live or observation.preserved):
            return None
        return attach_command(
            session_id, read_only=not observation.live, host=observation.host_session
        )

    async def remote_control(
        self, session_id: SessionId, desired_state: RemoteControlState
    ) -> RemoteControlState:
        if self.remote_control_refusal is not None:
            reason, self.remote_control_refusal = self.remote_control_refusal, None
            raise RemoteControlRefused(reason)
        return (
            desired_state
            if await self.inspect(session_id) is not None
            else RemoteControlState.UNKNOWN
        )

    async def remote_control_state(self, session_id: SessionId) -> RemoteControlState:
        """Answer from a list the test arms, for the same reason `trust_state` does.

        Defaults to UNKNOWN rather than to a direction: a fake that reported ACTIVE would
        make every press in every test that never thought about Remote Control turn it off,
        and the one case worth reaching on purpose -- an unreadable pane,
        where DEC-003 allows only *on* -- would become the case nobody could reach.
        """
        del session_id
        return (
            self.remote_control_states.pop(0)
            if self.remote_control_states
            else RemoteControlState.UNKNOWN
        )

    async def trust_state(self, session_id: SessionId) -> TrustState:
        """Answer from a set the test arms, so a fake never invents a blocked pane.

        Defaults to UNKNOWN: a fake that reported AWAITING by default would offer the trust
        row on every session in every test that never thought about trust.
        """
        del session_id
        return self.trust_states.pop(0) if self.trust_states else TrustState.UNKNOWN

    async def owner_dialog(self, session_id: SessionId) -> str | None:
        """Answer from what the test arms, or None: a fake never invents a dialog."""
        return self.owner_dialogs.get(str(session_id))

    async def answer_trust(self, session_id: SessionId) -> TrustAnswer:
        """A press that lands, because a fake has no dialog it could fail to read.

        `pressed=True` is the honest answer for this double: it counts the call and reports
        the cleared dialog the real runtime reports after a successful answer. A fake that
        said `pressed=False` would exercise the refusal sentence on every test that never
        thought about trust, which is the same defaulting mistake `trust_state` avoids one
        method up -- in the other direction.
        """
        del session_id
        self.trust_answers += 1
        return TrustAnswer(pressed=True, observed=TrustState.UNKNOWN)

    async def decline_trust(self, session_id: SessionId) -> TerminalObservation:
        """The other answer, so this fake stays as wide as the port it stands in for.

        A fake narrower than its port is how a gate that exists in production goes unexercised
        in tests — which is the failure `tests/integration/sqlite/test_trust_through_the_real_
        service.py` was written about, in this very feature. It ends the session, because that
        is what declining does; it does not model the live re-read, because a caller that needs
        to exercise the refusal wants the real terminal or a double that can say no.
        """
        self.trust_declines += 1
        return TerminalObservation(session_id, live=False, preserved=False)

    async def graceful_stop(
        self,
        session_id: SessionId,
        profile_id: ProfileId,
        *,
        only_if_idle: bool = False,
        turn_ended_at: datetime | None = None,
        answer_exit_tasks: bool = False,
    ) -> TerminalObservation:
        """End the fake process while retaining its inspectable session.

        A fake pane is always idle, so `only_if_idle` changes nothing here; a caller that needs
        the refusal wants the real terminal over a pane fixture.

        **Ownership is carried through the transition, not dropped at it.** A preserved pane
        keeps its `@remote_agents_*` marks in the real runtime — verified against tmux 3.4
        and pinned as Claim 6 in `tests/contract/adapters/tmux/test_feature_probe.py`: a pane
        whose process is killed under `remain-on-exit` reports `pane_dead=1` and still answers
        with its own pane-scoped options, so `parse_pane` still gets project and profile — so a
        fake that blanked them modelled a terminal the real one is not. It mattered from the
        moment PRESERVED became attachable (DEC-021): `SessionService.copy_attach` compares
        those two fields against the record, so a preserved observation with neither made the
        new read-only branch unreachable through this fake, and no fake-backed test could
        exercise the capability at all. Found by the Stage 3 gate's adversarial pass.

        This is the same reasoning `launch` records for recording them in the first place.
        """
        del profile_id, only_if_idle, turn_ended_at
        previous = self._observations.get(session_id)
        observation = TerminalObservation(
            session_id,
            live=False,
            preserved=True,
            project_id=previous.project_id if previous is not None else None,
            profile_id=previous.profile_id if previous is not None else None,
        )
        self._observations[session_id] = observation
        return observation

    async def cleanup(self, session_id: SessionId) -> str:
        """Remove a preserved fake session."""
        self._observations.pop(session_id, None)
        return ""

    async def send_binding_line(self, session_id: SessionId, line: str) -> PromptDelivery:
        self.binding_lines.append((session_id, line))
        return PromptDelivery(PromptOutcome.SENT)

    async def send_prompt(self, session_id: SessionId, text: str) -> PromptDelivery:
        """Record the message; answer the next armed delivery, or SENT to a live session.

        Armed like `trust_states`, one per call, so a test can drive a busy pane that becomes
        idle -- REFUSED, then SENT on the retry -- which is the queue's whole behaviour.
        """
        self.prompts.append((session_id, text))
        if self.prompt_deliveries:
            return self.prompt_deliveries.pop(0)
        observation = self._observations.get(session_id)
        if observation is None or not observation.live:
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.NOT_RUNNING)
        return PromptDelivery(PromptOutcome.SENT)

    async def force_stop(self, session_id: SessionId) -> TerminalObservation:
        """Remove a live fake session and report its verified termination."""
        self._observations.pop(session_id, None)
        return TerminalObservation(session_id, live=False, preserved=False)
