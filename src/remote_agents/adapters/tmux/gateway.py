"""Dedicated-socket tmux inventory and ownership boundary."""

from __future__ import annotations

import asyncio
import contextlib
import sys
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from remote_agents.adapters.tmux.codec import (
    PANE_FORMAT,
    ManagedPane,
    active_agent_args,
    binding_occupied,
    console_background_hook_args,
    console_binding_args,
    console_bindings_listing_args,
    console_clients_args,
    console_key_args,
    console_layout_args,
    console_layout_hook_args,
    console_option_args,
    console_pane_geometry_args,
    console_resize_pane_args,
    console_server_option_args,
    console_slot_mark_args,
    console_target,
    console_unbinding_args,
    console_zoom_args,
    console_zoom_pane_args,
    decode_selection,
    displaced_slot,
    display_message_args,
    exact_pane_target,
    exact_session_target,
    fit_ceiling,
    focus_pane_args,
    home_session_args,
    is_console_view,
    list_arrangement_args,
    paint_client_args,
    pane_column_args,
    pane_height_args,
    pane_mark_args,
    pane_title_args,
    parse_arrangement,
    parse_pane,
    parse_tagged_bindings,
    publish_selection_args,
    read_selection_args,
    rehome_agent_pane_args,
    rejoin_console_pane_args,
    remote_control_words_args,
    session_selected_args,
    split_console_pane_args,
    status_format_args,
    swap_pane_args,
    typing_args,
)
from remote_agents.adapters.tmux.composer import unstyled
from remote_agents.adapters.tmux.key_lock import SessionKeyLock
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.ports.console import (
    PANE_PROTECTED_OPTION,
    ConsoleBindingAction,
    ConsoleKeyTable,
    ConsolePaneSlot,
    HostedPane,
    RemoteControlMark,
    StatusBarKey,
    StatusBarPalette,
)
from remote_agents.ports.provider_descriptor import HookReviewDialog
from remote_agents.ports.terminal import TerminalTargetMissing
from remote_agents.ports.tmux_server import is_our_socket

_CLEANUP_SECONDS = 2.0
"""How long deleting a relay buffer after a failed paste may take before it is abandoned."""


class TmuxRunner(Protocol):
    """Argument-vector subprocess boundary used by the tmux adapter."""

    async def run(self, *argv: str) -> str: ...

    async def feed(self, data: str, *argv: str) -> str:
        """Run `argv` with `data` on its stdin -- how text reaches `load-buffer -` without ever
        being an argument (DEC-099)."""
        ...


class PromptPartway(RuntimeError):
    """tmux failed during a relayed delivery; `touched` says whether a load had begun.

    The caller's answer turns on it: before any buffer was loaded nothing can have reached the
    pane, so the message was refused; after, it may have landed, so it is unconfirmed.
    """

    def __init__(self, message: str, *, touched: bool) -> None:
        super().__init__(message)
        self.touched = touched


class KeysInterrupted(RuntimeError):
    """A guarded sequence stopped partway: the screen before its next key failed the re-check."""

    def __init__(self, capture: str, sent: int) -> None:
        super().__init__(f"stopped after {sent} key(s): the screen changed under the sequence")
        self.capture = capture
        self.sent = sent


@dataclass(frozen=True, slots=True)
class PromptSteps:
    """What one relayed delivery did, capture by capture, for the caller to judge.

    The gateway decides nothing: whether it may paste and whether it may press `Enter` are the
    caller's answers, asked of these very captures, so the judgement and the keystroke describe
    one observation.
    """

    before: str
    pasted: bool = False
    after_paste: str | None = None
    entered: bool = False
    after_enter: str | None = None
    title: str = field(default="", repr=False)
    """The pane's title, read with `before`: an agent can mark a running turn only there.

    Kept out of the repr: it is session-derived text (Codex puts the turn's topic in it), matched
    and never kept, so a log line that prints these steps must not carry it."""


@dataclass(frozen=True, slots=True)
class OrphanEvidence:
    """Read-only evidence for a pane that cannot be trusted as managed."""

    raw: str
    reason: str


_ABSENT_SERVER_SIGNATURES = ("no server running on", "error connecting to")

#: What tmux says to a query that lands while a killed server is still exiting: killing it
#: returns before the server has gone (measured 2026-10-17, 2 in 300 tries on tmux 3.4). It stays
#: an error everywhere (DEC-141): the same phrase from a server that is up would end every live
#: record. Only `server_started_at`, read once at boot, asks again until it clears.
_SERVER_EXITING = "server exited unexpectedly"
#: How often and how many times that one read asks again: 20 tries 0.1 s apart, about 2 s.
#: Counted, never read off the clock, as the restart-resume pass counts its own (DEC-127).
_EXITING_RETRIES = 20
_EXITING_PAUSE_SECONDS = 0.1
_ABSENT_TARGET_SIGNATURES = ("can't find session", "can't find pane", "session not found")

# tmux key names this adapter will bind: bare keys and function keys, optionally behind one
# C-/M- modifier. Deliberately narrower than what tmux accepts — a key is configuration, not
# input, and the closed shape keeps shell metacharacters out of the argv by construction.


def _retargeted(mark: tuple[str, ...], pane_id: str) -> tuple[str, ...]:
    """Point one codec-built pane mark at an exact pane id instead of its default target.

    The argv is still the codec's — only the value after `-t` is replaced, and only with a
    pane id the adapter read out of its own inventory, so DEC-001's "generated targets, never
    free text" holds. Written as a substitution rather than a second builder because a second
    builder is a second place for the option names to drift, which is what
    `test_the_mark_vocabulary_has_one_home.py` exists to prevent.
    """
    arguments = list(mark)
    arguments[arguments.index("-t") + 1] = exact_pane_target(pane_id)
    return tuple(arguments)


def _reports_absent_server(message: str) -> bool:
    """Recognize the dedicated server simply not being up, which means zero panes."""
    return any(signature in message for signature in _ABSENT_SERVER_SIGNATURES)


def _reports_absent_target(message: str) -> bool:
    """Recognize one named target being gone while the dedicated server still runs.

    A pane killed on its own — an OOM kill of its scope, say — leaves the server up and
    every other pane intact, so this is narrower than an absent server and has to be
    told apart from it: the server answering "that session is gone" is trustworthy
    evidence, whereas a server that cannot be reached says nothing about one target.
    """
    return any(signature in message for signature in _ABSENT_TARGET_SIGNATURES)


def _target_missing_or(error: RuntimeError, target: str) -> RuntimeError:
    """Retype a single-target failure that only means the target is already gone.

    Both an absent target and an absent server answer a single-target call the same way,
    because the dedicated server holds every managed pane: if it is not running, the pane
    it would have held is not either. Anything else is a real failure and keeps its type,
    so a broken tmux is never mistaken for an ended session.
    """
    message = str(error)
    if _reports_absent_target(message) or _reports_absent_server(message):
        return TerminalTargetMissing(f"managed target is gone: {target}")
    return error


def _decoded_lines(output: str) -> Iterator[tuple[str, ManagedPane | str | None]]:
    """Decode a `list-panes -a` body once, and let each caller apply its own policy.

    Yields `(line, ManagedPane)` for a trusted pane, `(line, reason)` for one that would not
    decode, and `(line, None)` for a line that is not evidence at all — blank, or the
    console's own view of itself. A console line is presentation exactly when it carries no
    managed mark; a *marked* pane hosted by the console is a displaced agent and comes back
    as evidence.

    Shared rather than written twice because the two callers want different things from the
    same reading — `inventory` keeps one pane per session and quarantines the rest, while
    `_claiming_panes` deliberately keeps them all — and both of this task's Critical findings
    lived in exactly these skip rules. Two copies of them is two chances to fix one and miss
    the other, and the bug that produces is a kill landing on the wrong pane.
    """
    for line in output.splitlines():
        if not line or is_console_view(line):
            yield line, None
            continue
        try:
            yield line, parse_pane(line)
        except ValueError as error:
            yield line, str(error)


def _is_home_listing(pane: ManagedPane) -> bool:
    """Whether this line lists the pane under the session that owns it.

    The one fact that tells "at home" from "displaced", and it has to be read off the
    *listing* rather than the pane: tmux reports a linked window's pane under every session
    linked to it, so a pane can be listed under the console and still be sitting in its own
    window. It is displaced only when no line puts it under its own name.
    """
    return pane.session_name == f"ra-{pane.session_id}"


@dataclass(frozen=True, slots=True)
class TmuxInventory:
    """Trusted managed panes and quarantined evidence from one dedicated server."""

    managed: tuple[ManagedPane, ...]
    orphans: tuple[OrphanEvidence, ...]

    @property
    def complete(self) -> bool:
        """A console slot paired with a visible displaced pane hides no missing agent."""
        return all(displaced_slot(item.raw, self.managed) for item in self.orphans)


class TmuxGateway:
    """Forbid default-server and broad-target paths before subprocess execution.

    **What each operation is allowed to name.** tmux's `ra-<uuid>:` is a *window* target: it
    resolves to whichever pane occupies that window at the moment of the call. So the rule is
    about what an operation means, not about which is tidier —

    - An operation that acts on **the agent** — reading its screen, typing at it, killing it —
      names a **pane id**, because the pane is the thing that carries the agent and the thing
      that moves. The only exception is a session marked under schema 1, which names no pane
      and never leaves its own window; it keeps the session target it has always used.
    - An operation that acts on **a container a person navigates** — creating the console,
      moving a client into it, focusing a window, attaching — names that container. There is
      no agent to miss: the owner is asking to be taken somewhere, and where they land is the
      answer rather than a mis-target.
    - `launch` names the session because it is what creates it, at the one moment the session
      has exactly one pane and there is nothing yet to resolve.

    Pinned by `tests/architecture/test_the_agent_is_addressed_by_pane.py`, so the split fails a
    test rather than a reading.
    """

    def __init__(
        self,
        socket_name: str,
        runner: TmuxRunner,
        *,
        intent_directory: Path = Path("/var/lib/remote-agents/intents"),
        key_lock_directory: Path | None = None,
    ) -> None:
        if not is_our_socket(socket_name):
            raise ValueError("a dedicated socket name is required")
        self._socket_name = socket_name
        self._runner = runner
        self._intent_directory = intent_directory
        self._key_lock_directory = key_lock_directory

    def _keys_for(self, session_id: SessionId) -> SessionKeyLock:
        """The lock every keystroke into this session's pane is sent under (BL-056).

        Shared by name with the other process when the composition gave a directory; without
        one, this process's senders are still serialised against each other.
        """
        return SessionKeyLock(self._key_lock_directory, session_id)

    async def server_started_at(self) -> datetime | None:
        """When the dedicated server started, or None when none is running.

        `inventory` answers an absent server with zero panes, because to reconcile the two are
        the same. To the resume-after-restart pass they are not, and neither is a server that
        started after a session did: either way that session's pane was lost with its server
        (a reboot, a power loss, a tmux crash), even if the console has since started a fresh
        one. Any failure other than the absent-server one is raised, as `inventory` raises it,
        and so is a server that lists no session (impossible while `exit-empty` is on, its
        default): the caller cannot tell when such a server started, and must not guess.
        `#{start_time}` is a server variable, so every session line carries the same value. It
        has one-second resolution, and a caller comparing it with a record's creation allows
        for that.

        A server caught exiting (`_SERVER_EXITING`, the moment after the server is killed) is asked
        again for about 2 s, because this read decides at boot whether sessions are resumed
        (DEC-127), and a `serve` started in that instant used to resume nothing. Past the bound
        the phrase is raised as before; any other error is raised at once (DEC-141, BL-136).
        """
        for retry in range(_EXITING_RETRIES + 1):
            try:
                output = await self._runner.run(
                    *self._base_argv(), "list-sessions", "-F", "#{start_time}"
                )
                break
            except RuntimeError as error:
                if _reports_absent_server(str(error)):
                    return None
                if _SERVER_EXITING not in str(error) or retry == _EXITING_RETRIES:
                    raise
            await asyncio.sleep(_EXITING_PAUSE_SECONDS)
        first = output.split("\n", 1)[0].strip()
        if not first.isdigit():
            raise RuntimeError("tmux reported no server start time")
        return datetime.fromtimestamp(int(first), UTC)

    async def inventory(self) -> TmuxInventory:
        """List panes only on the dedicated socket and quarantine malformed tags.

        A dedicated server that is not running holds no managed panes, which is an answer.
        Any other failure is raised rather than reported as an empty server, because a
        caller cannot tell the two apart and one of them means every session has ended.
        """
        try:
            output = await self._runner.run(
                *self._base_argv(), "list-panes", "-a", "-F", PANE_FORMAT
            )
        except RuntimeError as error:
            if _reports_absent_server(str(error)):
                return TmuxInventory((), ())
            raise
        managed: list[ManagedPane] = []
        orphans: list[OrphanEvidence] = []
        for line, decoded in _decoded_lines(output):
            if decoded is None:
                continue
            if isinstance(decoded, str):
                orphans.append(OrphanEvidence(line, decoded))
                continue
            pane = decoded
            # One observation per session identity — reconciliation keys evidence by
            # session. Every session this service launches is single-window, so a second
            # valid line for a known identity is either a repeat listing (dropped, first
            # wins) or a hand-grown extra window whose liveness *disagrees* with the first
            # — and a disagreement is ambiguous evidence, quarantined where a reader can
            # see it, never silently resolved in either direction.
            #
            # The pane id is what tells those two apart, and it has to now: a pane-scoped
            # mark is intrinsic to the pane, so tmux's re-listing of one pane under another
            # session carries the identity too, where a session-scoped mark never did. Same
            # pane id means one pane seen twice, and one pane cannot be in two states, so a
            # difference between two listings of it is a listing artifact rather than a
            # second window. Only *distinct* panes claiming one session are ambiguous.
            #
            # Keyed on the pane id alone. The liveness comparison this replaces was doing two
            # wrong things at once: on a repeat listing it was redundant, since one physical
            # pane cannot disagree with itself inside a single snapshot; and on two *distinct*
            # panes it silently swallowed the case where both happen to be alive — a
            # hand-grown second window whose evidence then vanished with nothing quarantined
            # for a reader to see, which is precisely the ambiguous half of DEC-020.
            earlier = next((p for p in managed if p.session_id == pane.session_id), None)
            if earlier is not None:
                if pane.pane_id != earlier.pane_id:
                    orphans.append(OrphanEvidence(line, "duplicate session evidence disagrees"))
                elif _is_home_listing(pane) and not _is_home_listing(earlier):
                    # Same pane, second listing, and *this* is the one under the pane's own
                    # session. Which of the two arrives first is alphabetical: `list-panes -a`
                    # emits sessions in name order, so a linked window's duplicate under
                    # `ra-console` precedes its home line for every session id sorting after
                    # the literal "console" — roughly the quarter beginning d, e or f. First
                    # wins was therefore deciding `session_name`, and with it `host_session`
                    # and the owner's copyable attach target (DEC-039), by sort order: a
                    # session that had never been displaced handed back `ra-console:`.
                    # Verified on tmux 3.4 (2026-08-19) with two ids either side of "console".
                    managed[managed.index(earlier)] = pane
                continue
            managed.append(pane)
        return TmuxInventory(tuple(managed), tuple(orphans))

    async def pane_for(self, session_id: SessionId) -> str | None:
        """Return the pane id currently carrying one identity, or None if none does.

        Asked fresh on every call and never cached, because the pane is the thing that
        moves: an answer taken once at launch is right until the first exchange and quietly
        wrong afterwards, which is the whole failure this addressing exists to remove.

        `None` has two causes that deliberately share an answer — a session marked under
        schema 1, whose identity lives on the session and names no pane, and a session that
        is gone. Both mean the same thing to a caller: there is no pane here to address. A
        third case never reaches here: two panes claiming one identity are resolved a level
        up, in `inventory`, which keeps one and quarantines the other (DEC-020), so this
        method never chooses between candidates.

        **Liveness is deliberately not a filter.** A PRESERVED pane still carries its mark
        and still resolves, because its retained output is the thing PRESERVED exists to
        keep and `capture` must reach it (DEC-021). The cost is that callers own the
        liveness question: verified against tmux 3.4, `send-keys` at a dead pane exits 0 and
        does nothing, so a caller that types without checking gets a success for a keystroke
        that went nowhere — which is exactly the never-sent stop DEC-022 requires be told
        apart from a sent one.
        """
        inventory = await self.inventory()
        return next(
            (
                pane.pane_id
                for pane in inventory.managed
                if pane.session_id == session_id and pane.pane_scoped
            ),
            None,
        )

    async def sole_live_owner(self, session_id: SessionId) -> ManagedPane | None:
        panes = await self._claiming_panes(session_id)
        if len(panes) == 1 and panes[0].pane_scoped and panes[0].live:
            return panes[0]
        return None

    async def upgrade_pane_identity(self) -> tuple[SessionId, ...]:
        """Give every session still marked under schema 1 an identity on its own pane.

        A one-time repair for sessions that were launched before identity moved to the pane
        (DEC-038). They stayed manageable — listed, captured, typed at, stopped, all through
        the session target they have always had — but they gained no *pane* to address, and
        the swap console can only display a session by exchanging its pane. So the owner
        clicked a row and nothing happened, with only a log line to say why.

        Nothing here is inferred. `inventory` has already decoded which session, project and
        profile each pane belongs to, and `pane_scoped` already says whether the mark is the
        pane's own or inherited from its session; this writes the identity it was given onto
        the pane it was found on. A session that already owns its pane is skipped, so running
        it twice is not a second write.

        **Deliberately not automatic.** It is a write onto a running agent's pane, and the
        owner asks for it — named by the message the console shows when a session will not
        display. The session-scoped marks are left in place: they are what the legacy read
        path still uses, removing them would be a second change with its own failure mode,
        and a pane that owns its identity no longer consults them.
        """
        upgraded: list[SessionId] = []
        for pane in (await self.inventory()).managed:
            if pane.pane_scoped:
                continue
            for mark in pane_mark_args(pane.session_id, pane.project_id, pane.profile_id):
                # `pane_mark_args` builds a pane-scoped `set-option` against a *target*; the
                # launch path passes the session's own single pane, and here the pane id is
                # already known and is the only correct target — a schema-1 session's window
                # may hold an operator's hand-split pane beside the agent.
                await self._runner.run(*self._base_argv(), *_retargeted(mark, pane.pane_id))
            upgraded.append(pane.session_id)
        return tuple(upgraded)

    async def _following_target(self, session_id: SessionId) -> str:
        """Return the target that follows this agent: its pane if it has one, else its session.

        The one place the two addressing schemes meet, so an operation cannot pick a scheme
        by accident and the fallback cannot drift between callers. A resolved pane id is
        exact and stays correct wherever the pane is hosted; the session target is what a
        schema-1 session has always used and still means the right thing, because a session
        marked under schema 1 has never been anywhere but its own window.

        The fallback is what keeps the upgrade continuous. Refusing to act on an
        unresolvable session would have stopped every already-running session working on the
        day this shipped, which is a worse failure than the one being fixed.

        A resolution that *fails* is a different answer from one that comes back without
        this pane, and it does **not** fall back. "I could not find out where the agent is"
        must never become "address its session target", because that target is a *window*
        target: tmux resolves it to whichever pane is there now, which after an exchange is
        not the agent. An earlier draft did fold the two together, reasoning that the
        operation would meet the same broken tmux one line later — but that only holds if
        the failure is symmetric, and a listing can fail transiently while a single-target
        call against the vacated window succeeds perfectly, against the wrong pane. On the
        `capture` path that misreads somebody else's screen; on the `send_keys` path it
        types into their terminal, and DEC-016 puts a bare Enter on that path.

        So the error is retyped and raised. A caller that could answer "already gone" still
        can — `_target_missing_or` keeps that signal — and a genuinely broken tmux still
        arrives as itself rather than as an ended session.
        """
        home = f"ra-{session_id}"
        try:
            claiming = await self._claiming_panes(session_id)
        except RuntimeError as error:
            raise _target_missing_or(error, home) from error
        owned = next((pane for pane in claiming if pane.pane_scoped), None)
        if owned is not None:
            return exact_pane_target(owned.pane_id)
        # The legacy shape, and the fallback's precondition **checked rather than asserted**.
        # A schema-1 session names no pane, so the session target is only exact while that
        # session's own window still holds the pane claiming this identity. An earlier version
        # took that as given — "a schema-1 session has never been anywhere but its own window"
        # — which is true of the shipped console and not enforced anywhere. Displace such a
        # pane and the mark stops decoding (a schema-1 mark under a foreign name is
        # inheritance, not identity), so nothing resolves, and falling back would read and
        # type at whatever moved in. Measured by the close-out evaluator, which swapped a
        # legacy pane out and watched `capture` return a stranger's screen and `send_keys`
        # land in their terminal.
        if any(pane.session_name == home for pane in claiming):
            return exact_session_target(home)
        raise TerminalTargetMissing(f"managed target is gone: {home}")

    async def capture(self, session_id: SessionId, *, styled: bool = False) -> str:
        """Capture only one exact managed pane, without escape sequences unless `styled`.

        `styled` (`-e`) is for the composer classifier alone, which needs the dim attribute to
        tell a suggestion from a typed draft; nothing styled is ever shown to anyone.
        """
        target = await self._following_target(session_id)
        try:
            return await self._runner.run(
                *self._base_argv(),
                "capture-pane",
                "-p",
                *(("-e",) if styled else ()),
                "-t",
                target,
            )
        except RuntimeError as error:
            raise _target_missing_or(error, f"ra-{session_id}") from error

    async def capture_output(self, session_id: SessionId) -> str:
        """Capture what one managed pane has to show its owner, without escape sequences.

        A dead pane also gives its last line of history. tmux writes `Pane is dead` with a
        linefeed at the bottom of the screen, which always scrolls one line away, and for an
        agent that printed one fatal error that line is all it said. A live pane reads only its
        screen, as `capture` does.
        """
        target = await self._following_target(session_id)
        try:
            dead = await self._runner.run(
                *self._base_argv(), "display-message", "-p", "-t", target, "#{pane_dead}"
            )
            return await self._runner.run(
                *self._base_argv(),
                "capture-pane",
                "-p",
                *(("-S", "-1") if dead.strip() == "1" else ()),
                "-t",
                target,
            )
        except RuntimeError as error:
            raise _target_missing_or(error, f"ra-{session_id}") from error

    async def pane_title(self, session_id: SessionId) -> str:
        """Read one managed pane's title without capturing its terminal contents."""
        target = await self._following_target(session_id)
        try:
            return await self._runner.run(*self._base_argv(), *pane_title_args(target))
        except RuntimeError as error:
            raise _target_missing_or(error, f"ra-{session_id}") from error

    async def send_keys(self, session_id: SessionId, keys: tuple[str, ...]) -> None:
        """Send a profile-owned fixed key sequence to one exact managed target.

        Resolved **once for the whole sequence**, deliberately, and worth being precise
        about what that buys. A resolved pane id is a handle to one physical pane: every key
        in the loop reaches that same pane however many exchanges happen meanwhile, so the
        sequence cannot be split across two terminals. That protection belongs to the
        pane-id branch alone — the session-target fallback is a *window* target that tmux
        re-resolves on each `send-keys` subprocess, so a sequence addressed that way can
        still split if the window's occupant changes midway. Resolving once does not fix
        that and is not claimed to; what removes it is the pane id, which a schema-1 session
        does not have. The rest of what once-per-sequence buys is round-trips: one listing
        per stop rather than one per keystroke.
        """
        if not keys:
            raise ValueError("graceful stop requires a fixed key sequence")
        target = await self._following_target(session_id)
        # The whole sequence under one hold, so no other sender's keys land between two of
        # these (BL-056).
        async with self._keys_for(session_id):
            try:
                # Out of any mode first, or the keys go to the mode (see `deliver_prompt`).
                await self._runner.run(*self._base_argv(), "copy-mode", "-q", "-t", target)
            except RuntimeError as error:
                raise _target_missing_or(error, f"ra-{session_id}") from error
            for index, key in enumerate(keys):
                try:
                    await self._runner.run(*self._base_argv(), "send-keys", "-t", target, key)
                except RuntimeError as error:
                    # Retyped like every other single-target operation. A pane that vanishes
                    # between two keys left the caller a raw RuntimeError, so a stop interrupted
                    # by the agent exiting mid-sequence was indistinguishable from a broken
                    # tmux — and DEC-022 turns on telling those apart.
                    raise _target_missing_or(error, f"ra-{session_id}") from error
                if index < len(keys) - 1:
                    await asyncio.sleep(0.15)

    async def select_review_row(
        self,
        owner: ManagedPane,
        dialog: HookReviewDialog,
        count: int,
        cursor: int,
        same_set: Callable[[], Awaitable[bool]],
        row: int,
    ) -> bool:
        """Hold the pane's interprocess lock through movement and the final capture."""
        target = exact_pane_target(owner.pane_id)
        async with self._keys_for(owner.session_id):
            while await same_set():
                current = await self.sole_live_owner(owner.session_id)
                if current is None or (
                    current.pane_id,
                    current.process_id,
                    current.project_id,
                    current.profile_id,
                ) != (owner.pane_id, owner.process_id, owner.project_id, owner.profile_id):
                    return False
                mode = await self._runner.run(
                    *self._base_argv(), "display-message", "-p", "-t", target, "#{pane_in_mode}"
                )
                if mode.strip() != "0":
                    return False
                # Preserve an owner's existing mode on refusal. Close a mode opened
                # since the check before verifying the actual menu for this key.
                await self._runner.run(*self._base_argv(), "copy-mode", "-q", "-t", target)
                capture = await self._runner.run(
                    *self._base_argv(), "capture-pane", "-p", "-e", "-t", target
                )
                if dialog.menu(unstyled(capture)) != (count, cursor) or not dialog.highlighted(
                    capture, cursor
                ):
                    return False
                key = "Enter" if cursor == row else ("Down" if cursor < row else "Up")
                await self._runner.run(*self._base_argv(), "send-keys", "-t", target, key)
                if cursor == row:
                    return True
                cursor += 1 if cursor < row else -1
                await asyncio.sleep(0.15)
            return False

    async def send_keys_when(
        self,
        session_id: SessionId,
        keys: tuple[str, ...],
        allowed: Callable[[str], bool],
        *,
        between: Callable[[str], bool] | None = None,
    ) -> str | None:
        """Send `keys` only onto a screen `allowed` accepts, judged and typed under one lock hold.

        One styled capture (`-e`, so a dim suggestion is told from a draft), then the caller's
        predicate, then the keys -- all inside the session's key lock, so neither another sender
        nor a second look can come between the check and the keys it licenses (BL-055, BL-056).
        This is the relay's shape (`deliver_prompt`, DEC-099) for a fixed sequence, and so is its
        accepted cost: the lock keeps other senders out, not the agent, which can still raise a
        dialog between the capture and the first key. Returns the capture that refused, or None
        once every key is sent.

        `between`, when given, is asked of a fresh styled capture before every key after the
        first, so a later `Enter` does not follow blind onto a dialog that came up while the
        sequence was being typed (`/exit Enter Enter`); if it refuses, the rest is not sent and
        `KeysInterrupted` says how many keys were.
        """
        if not keys:
            raise ValueError("a guarded key sequence must not be empty")
        target = await self._following_target(session_id)
        async with self._keys_for(session_id):
            try:
                capture = await self._runner.run(
                    *self._base_argv(), "capture-pane", "-p", "-e", "-t", target
                )
            except RuntimeError as error:
                raise _target_missing_or(error, f"ra-{session_id}") from error
            if not allowed(capture):
                return capture
            try:
                # Out of any mode before the first key, or the keys go to the mode (see
                # `deliver_prompt`); after the look, so a refusal leaves the owner's scroll-back.
                await self._runner.run(*self._base_argv(), "copy-mode", "-q", "-t", target)
            except RuntimeError as error:
                raise _target_missing_or(error, f"ra-{session_id}") from error
            # Inline rather than shared with `send_keys`: every `send-keys` argv must sit inside
            # a `_keys_for` block to exist (`test_key_lock.py` parses this file for it).
            for index, key in enumerate(keys):
                try:
                    if index and between is not None:
                        now = await self._runner.run(
                            *self._base_argv(), "capture-pane", "-p", "-e", "-t", target
                        )
                        if not between(now):
                            raise KeysInterrupted(now, index)
                    await self._runner.run(*self._base_argv(), "send-keys", "-t", target, key)
                except KeysInterrupted:
                    raise
                except RuntimeError as error:
                    raise _target_missing_or(error, f"ra-{session_id}") from error
                if index < len(keys) - 1:
                    await asyncio.sleep(0.15)
        return None

    async def deliver_prompt(
        self,
        session_id: SessionId,
        text: str,
        *,
        may_paste: Callable[[str, str], bool],
        may_enter: Callable[[str], bool],
        settle: float,
        submitted: Callable[[str], bool] | None = None,
    ) -> PromptSteps:
        """Paste `text` into one managed pane and press `Enter`, each only if the caller agrees.

        Read the title and capture, then paste only if `may_paste` accepts the two; capture again,
        then one `Enter` only if `may_enter` accepts that; capture once more, and up to twice
        again while `submitted` does not accept the capture. All of it under the
        session's key lock, so no other sender's keys land between the check and the keystroke
        (BL-056). The text reaches tmux on `load-buffer`'s stdin, into a buffer named for the
        session, and is pasted bracketed with its line feeds kept (`-p -r`) and the buffer deleted
        (`-d`) -- never as a `send-keys` argument, so no word in it can act as a key name.
        """
        target = await self._following_target(session_id)
        buffer = f"ra-relay-{session_id}"
        async with self._keys_for(session_id):
            # Set *before* the load is awaited: tmux can create the buffer and the call still be
            # cancelled (the relay's time bound) before it returns, and the owner's words must
            # not be left on the server for that.
            loading = False
            pasted = False
            try:
                # The title first, then the screen, both inside this hold: Codex draws no busy
                # line while it streams its answer and marks the turn only in its title.
                title = await self._runner.run(*self._base_argv(), *pane_title_args(target))
                title = title.rstrip("\n")
                before = await self._runner.run(
                    *self._base_argv(), "capture-pane", "-p", "-e", "-t", target
                )
                if not may_paste(before, title):
                    return PromptSteps(before, title=title)
                # Out of any mode before anything is typed. In copy-mode or view-mode a key goes
                # to the mode, not the agent: `Enter` is swallowed, and `/` opens a search prompt
                # that `send-keys` waits on for as long as any client is attached -- a rollover's
                # `/exit` held the operation lock 3.5 hours that way (v0.70.3). The wheel enters
                # copy-mode (the console turns `mouse` on), and a binding whose shell command
                # prints shows it in view-mode. `capture-pane` reads the screen under the mode, so
                # the look above is unchanged by it. `-q` leaves every mode, and is a no-op on a
                # pane in none or a dead one (measured, tmux 3.4); the owner's scroll position
                # is the cost, paid only when something is about to be typed.
                await self._runner.run(*self._base_argv(), "copy-mode", "-q", "-t", target)
                loading = True
                await self._runner.feed(text, *self._base_argv(), "load-buffer", "-b", buffer, "-")
                await self._runner.run(
                    *self._base_argv(), "paste-buffer", "-d", "-p", "-r", "-b", buffer, "-t", target
                )
                pasted = True
                # Read up to three times: a paste can be drawn a frame late, and a draft left
                # unsubmitted is a draft a later stop's Enter would submit.
                for _look in range(3):
                    await asyncio.sleep(settle)
                    after_paste = await self._runner.run(
                        *self._base_argv(), "capture-pane", "-p", "-e", "-t", target
                    )
                    if may_enter(after_paste):
                        break
                else:
                    return PromptSteps(before, True, after_paste, title=title)
                await self._runner.run(*self._base_argv(), "send-keys", "-t", target, "Enter")
                # Read up to three times, never pressing again: OpenCode 2.6.4 keeps a session's
                # first message in its box for about 0.7 s after Enter (measured 2026-12-20,
                # `opencode/composed_submitting.txt`), past one settle.
                for _look in range(3):
                    await asyncio.sleep(settle)
                    after_enter = await self._runner.run(
                        *self._base_argv(), "capture-pane", "-p", "-e", "-t", target
                    )
                    if submitted is None or submitted(after_enter):
                        break
                return PromptSteps(before, True, after_paste, True, after_enter, title=title)
            except RuntimeError as error:
                retyped = _target_missing_or(error, f"ra-{session_id}")
                if isinstance(retyped, TerminalTargetMissing):
                    raise retyped from error
                raise PromptPartway(str(error), touched=loading) from error
            finally:
                if loading and not pasted:
                    # The owner's words must not outlive a failed paste on the server. Bounded
                    # on its own: this can run while the caller's bound is cancelling us, and a
                    # tmux that hung the paste could hang this too.
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(
                            self._runner.run(*self._base_argv(), "delete-buffer", "-b", buffer),
                            _CLEANUP_SECONDS,
                        )

    async def pane_arrangement(self, *, live_only: bool = False) -> tuple[HostedPane, ...]:
        """Every pane on the server, with where it is shown and whose it is.

        One listing answers both halves of the swap model's only question. An exchange leaves
        the agent's pane hosted by the console and the pane it displaced parked in that
        agent's own window, so a caller needs the panes it does *not* own as much as the ones
        it does — which is why this is `list-panes -a` and not a console-scoped read, and why
        it deliberately keeps the console's own view that `inventory` drops as noise.

        Deduplicated per **pane**, where `inventory` dedups per **session** — different
        questions over the same duplicate rows, resolved by the same rule (see below).

        Presentation, never evidence. `inventory` is what reconciliation reads: it decodes
        identity, dedups per session, and quarantines anything ambiguous (DEC-020). This one
        reports position and hosting with no policy at all, and a line it cannot decode is
        dropped rather than quarantined — a malformed line here costs the composer one pane it
        will not move, where in `inventory` it would be a session whose state nobody could
        explain. An absent server is an empty arrangement rather than a failure, for the same
        reason every other console read answers that way: there is nothing being shown.
        """
        try:
            output = await self._runner.run(
                *self._base_argv(), *list_arrangement_args(live_only=live_only)
            )
        except RuntimeError as error:
            # Absent *server* only. Every other reader here also allows the absent-*target*
            # signatures, because every other reader names one — and this one does not:
            # `list-panes -a` asks about the server, so "can't find session" is not an answer
            # it can get. Copying the wider check across would have added a branch no test
            # could reach, which reads as caution and is really an untested path.
            if _reports_absent_server(str(error)):
                return ()
            raise
        arrangement: dict[str, HostedPane] = {}
        for line in output.splitlines():
            if not line:
                continue
            try:
                pane = HostedPane(*parse_arrangement(line))
            except ValueError:
                continue
            # One row per pane, keeping the listing under the pane's **own** session.
            #
            # A linked window lives in two sessions, so tmux emits its panes twice — once
            # under `ra-<uuid>`, once under `ra-console`. The console-side row reports no host
            # at all, because the console is not a managed session, so a caller taking it
            # believes the pane is being *shown by the console* when it is really sitting at
            # home with a tab pointing at it. That is DEC-039's rule one layer down: a pane
            # still listed under its own session is at home, whatever else links its window,
            # and `inventory` already resolves the same duplicate the same way. Left to
            # disagree, the two reads answer differently about where the same pane is.
            seen = arrangement.get(pane.pane_id)
            if seen is None or (seen.on_console and not pane.on_console):
                arrangement[pane.pane_id] = pane
        return tuple(arrangement.values())

    async def split_console_pane(
        self,
        target_pane: str,
        command: tuple[str, ...],
        cwd: Path,
        *,
        vertical: bool,
        percent: int,
        before: bool = False,
    ) -> str:
        """Split one console pane, run a command in the new one, and answer with its id.

        The id comes back from tmux itself (`-P -F`) rather than from a listing afterwards:
        the composer needs it for the next split and for the slot mark, and taking "the last
        pane in the window" would be a guess the moment anything else splits concurrently.
        """
        try:
            output = await self._runner.run(
                *self._base_argv(),
                *split_console_pane_args(
                    target_pane, command, cwd, vertical=vertical, percent=percent, before=before
                ),
            )
        except RuntimeError as error:
            # Typed like every other single-target console operation: the pane being split can
            # vanish between the composer deciding to split it and the call landing.
            raise _target_missing_or(error, target_pane) from error
        pane_id = output.strip()
        if not pane_id.startswith("%"):
            raise RuntimeError(f"tmux did not name the pane it created: {output!r}")
        return pane_id

    async def normalize_console_layout(
        self, main_percent: int, column: Sequence[tuple[str, int]]
    ) -> None:
        """Put the console window back in its declared proportions after a rebuild.

        Several calls rather than one because tmux has no single verb for it, and they are
        ordered: the main width is an option the layout *reads*, so it is set first, and the
        column is resized after it because `select-layout` divides the right column evenly.
        """
        for arguments in console_layout_args(main_percent, column):
            await self._runner.run(*self._base_argv(), *arguments)

    async def console_pane_geometry(self) -> tuple[tuple[str, int], ...]:
        """Read the console's pane widths, and the window's, in one call.

        The window width arrives repeated on every line -- tmux's shape, not ours -- and is
        returned once under the empty id so a caller reads both facts from one answer. An
        absent server or console is an empty answer rather than a raise: a console that is not
        there cannot be folded, and DEC-036 makes that a log line, not a crash.
        """
        try:
            output = await self._runner.run(*self._base_argv(), *console_pane_geometry_args())
        except RuntimeError as error:
            message = str(error)
            if _reports_absent_server(message) or _reports_absent_target(message):
                return ()
            raise
        panes: list[tuple[str, int]] = []
        window = 0
        for line in output.splitlines():
            pane_id, _, rest = line.strip().partition("|")
            width, _, window_width = rest.partition("|")
            if not pane_id.startswith("%") or not width.isdigit():
                continue
            panes.append((pane_id, int(width)))
            if window_width.isdigit():
                window = int(window_width)
        if not panes:
            return ()
        return (*panes, ("", window))

    async def resize_console_pane(self, pane_id: str, width: int) -> None:
        """Move one pane's edge.

        Raises rather than swallowing, and that is deliberate: this module has no logger and
        does not want one. DEC-036's "every failure ends in a log line" is the *composer's*
        contract, and `application/console.py` is where every other gateway failure is caught
        and written down. A second, quieter policy here would leave the composer believing a
        slide it never made.
        """
        await self._runner.run(*self._base_argv(), *console_resize_pane_args(pane_id, width))

    async def zoom_console_pane(self, pane_id: str, *, wanted: bool) -> None:
        """Zoom or unzoom the window on one pane, reading the current flag first.

        The read is what makes this idempotent: tmux's verb is a toggle, and the composer
        calls this after every exchange, so a caller that could not tell "already folded" from
        "not folded" would unfold the column on the owner each time they displayed an agent.
        """
        try:
            zoomed = await self._runner.run(
                *self._base_argv(),
                "display-message",
                "-p",
                "-t",
                console_target(),
                "#{window_zoomed_flag}",
            )
        except RuntimeError as error:
            message = str(error)
            if _reports_absent_server(message) or _reports_absent_target(message):
                return
            raise
        for arguments in console_zoom_pane_args(
            pane_id, zoomed=zoomed.strip() == "1", wanted=wanted
        ):
            await self._runner.run(*self._base_argv(), *arguments)

    async def server_pid(self) -> int | None:
        """The dedicated server's process id, or None when no server is running.

        Read by `doctor` (BL-147): every pane inherits the server's AppArmor label, and the
        server outlives a service restart (`KillMode=process`), so the server -- not the
        service -- is the process whose label decides whether a pane can start a sandbox.
        """
        try:
            output = await self._runner.run(*self._base_argv(), "display-message", "-p", "#{pid}")
        except RuntimeError as error:
            if _reports_absent_server(str(error)):
                return None
            raise
        text = output.strip()
        return int(text) if text.isdigit() else None

    async def read_console_option(self, name: str) -> str:
        """One window option, empty when unset -- which is every console built before this."""
        try:
            output = await self._runner.run(*self._base_argv(), *console_option_args(name, None))
        except RuntimeError as error:
            message = str(error)
            if _reports_absent_server(message) or _reports_absent_target(message):
                return ""
            raise
        return output.strip()

    async def write_console_option(self, name: str, value: str) -> None:
        """Record one window option. Raises; the composer owns the log line (DEC-036)."""
        await self._runner.run(*self._base_argv(), *console_option_args(name, value))

    async def write_console_server_option(self, name: str, value: str) -> None:
        """Set one global session option on our server. Raises; the composer logs (DEC-036).

        `_base_argv()` is what confines this to our socket, and it is the only thing that
        does — `console_server_option_args` deliberately builds no target, because a target
        would be a second, weaker answer to a question this already answers absolutely.
        """
        await self._runner.run(*self._base_argv(), *console_server_option_args(name, value))

    async def rehome_agent_pane(self, session_id: SessionId, pane_id: str) -> None:
        """Recreate an agent's own session around a placeholder, move the agent in, end it.

        Three calls. The placeholder exists only because `new-session` needs a pane to start
        with; once the agent has joined it, killing it leaves the agent alone in its window,
        which is the shape `launch` makes. If the move fails, the placeholder is killed so no
        empty session is left claiming the agent's name; it would end in 30 s anyway.
        """
        placeholder = (
            await self._runner.run(*self._base_argv(), *home_session_args(session_id))
        ).strip()
        try:
            await self._runner.run(
                *self._base_argv(), *rehome_agent_pane_args(pane_id, placeholder)
            )
        except RuntimeError as error:
            with contextlib.suppress(RuntimeError):
                await self._runner.run(
                    *self._base_argv(), "kill-pane", "-t", exact_pane_target(placeholder)
                )
            raise _target_missing_or(error, pane_id) from error
        await self._runner.run(
            *self._base_argv(), "kill-pane", "-t", exact_pane_target(placeholder)
        )

    async def rejoin_console_pane(
        self,
        pane_id: str,
        beside_pane: str,
        *,
        vertical: bool,
        percent: int,
        before: bool = False,
    ) -> None:
        """Move one of the console's own panes back into the console window.

        The counterpart to `swap_panes` for the case a swap cannot serve, and the port records
        why. Typed like every other single-target console operation: either pane can vanish
        between the composer deciding to move it and the call landing, and the pane the
        composer is trying to *rescue* is the one worth naming when it does.
        """
        try:
            await self._runner.run(
                *self._base_argv(),
                *rejoin_console_pane_args(
                    pane_id, beside_pane, vertical=vertical, percent=percent, before=before
                ),
            )
        except RuntimeError as error:
            raise _target_missing_or(error, pane_id) from error

    async def mark_console_slot(self, pane_id: str, slot: ConsolePaneSlot) -> None:
        """Mark one pane as one of the console's three, so an exchange cannot lose track of it.

        Idempotent by nature — setting the same option to the same value twice is one state —
        so a caller may run it on every start without checking. What it must never be given
        is a pane carrying an agent's identity; that decision belongs to the composer, which
        can see the whole arrangement, and is not re-litigated here.
        """
        try:
            await self._runner.run(*self._base_argv(), *console_slot_mark_args(pane_id, slot))
        except RuntimeError as error:
            raise _target_missing_or(error, pane_id) from error

    async def publish_selection(self, session_id: SessionId | None) -> None:
        """Record which session the console has selected, for every pane process to read.

        Not wrapped in `_target_missing_or`, and the difference from its neighbours is the
        point: those address a *pane* that an exchange may have moved or an owner may have
        killed, so "the target is gone" is a real answer they must translate. This addresses
        the console session itself, which is the thing the caller is running inside — if it is
        gone, the caller is too.

        A failure here is not fatal to the caller, but it is **not** harmless either, and an
        earlier version of this paragraph said it was. It claimed a console that cannot write
        the option is one "whose session keys fall back to no session selected". That is true only
        before the first successful write: `set-option` failing does not clear the option, so
        after one success every later failure leaves the *previous* value standing while the
        cursor moves on. The keys then act on a stale row rather than on nothing.

        It is still not raised, because the caller is a cursor move and there is nothing useful
        for it to do about a tmux that will not answer. What contains the consequence is
        DEC-007's re-read at issue time — the named session must still exist and still permit
        the action — plus the fact that the next successful publication corrects it.
        """
        await self._runner.run(*self._base_argv(), *publish_selection_args(session_id))

    async def install_status_bar(
        self, keys: Sequence[StatusBarKey], palette: StatusBarPalette
    ) -> None:
        """Set the console session's status options: the function-key bar (DEC-105).

        Idempotent, so every `ensure` and every theme switch may issue it again. Raises; the
        composer and the theme switch each log, because a bar that will not draw costs the
        owner the bar and never the console.
        """
        for arguments in status_format_args(keys, palette):
            await self._runner.run(*self._base_argv(), *arguments)
        # The terminal behind the console takes its window colour: hooks for the next attach and
        # detach, and a paint now for a client already attached, whose hook ran with the
        # palette before this one (a theme switch, or panes that started after the attach).
        for arguments in console_background_hook_args(palette.window):
            await self._runner.run(*self._base_argv(), *arguments)
        clients = await self._runner.run(*self._base_argv(), *console_clients_args())
        for tty in clients.split():
            await self._runner.run(*self._base_argv(), *paint_client_args(tty, palette.window))

    async def fit_pane_height(self, pane_id: str, rows: int) -> None:
        """Resize one console pane to *rows* rows; tmux takes them from the pane below. Raises.

        Capped at what the pane below can spare (`fit_ceiling`): past that tmux takes the rows
        from the pane above, and a later shrink gives them to the pane below instead, so the
        sessions list lost rows on every oversized fit until it was one row high.
        """
        listing = await self._runner.run(*self._base_argv(), *pane_column_args(pane_id))
        ceiling = fit_ceiling(pane_id, listing)
        if ceiling is None:
            return
        await self._runner.run(*self._base_argv(), *pane_height_args(pane_id, min(rows, ceiling)))

    async def install_layout_hooks(
        self, main_percent: int, column: Sequence[tuple[str, int]]
    ) -> None:
        """Set the console session's attach and resize hooks to re-apply its layout.

        Idempotent: `set-hook` replaces the hook, so every `ensure` may issue it again with the
        pane ids it has now. Raises; the composer logs.
        """
        for arguments in console_layout_hook_args(main_percent, column):
            await self._runner.run(*self._base_argv(), *arguments)

    async def publish_session_selected(self, selected: bool | None) -> None:
        """Publish whether the sessions cursor rests on a row, for the bar (DEC-105).

        Raises, like `publish_selection` beside it and for its reason: the caller is a cursor
        move with nothing useful to do about a tmux that will not answer, so it logs.
        """
        await self._runner.run(*self._base_argv(), *session_selected_args(selected))

    async def publish_typing(self, typing: bool | None, *, pane_id: str | None = None) -> None:
        """Publish whether a text entry holds the keyboard, for the bar. Raises."""
        if pane_id is not None:
            if not pane_id.startswith("%") or not pane_id[1:].isdigit():
                raise ValueError("Invalid console pane ID")
            await self._runner.run(
                *self._base_argv(),
                "set-option",
                "-p",
                "-t",
                pane_id,
                PANE_PROTECTED_OPTION,
                "1" if typing else "0",
            )
            protected = await self._runner.run(
                *self._base_argv(),
                "list-panes",
                "-t",
                console_target(),
                "-F",
                "#{pane_id}",
                "-f",
                f"#{{==:#{{{PANE_PROTECTED_OPTION}}},1}}",
            )
            typing = bool(protected.strip())
        await self._runner.run(*self._base_argv(), *typing_args(typing))

    async def publish_remote_control(
        self, marks: Sequence[RemoteControlMark] | None, palette: StatusBarPalette
    ) -> None:
        """Publish the Remote Control readings for the bar's right end, full and compact."""
        for arguments in remote_control_words_args(marks, palette):
            await self._runner.run(*self._base_argv(), *arguments)

    async def console_pane_focused(self, pane_id: str) -> bool:
        current = await self._runner.run(
            *self._base_argv(), "display-message", "-p", "-t", console_target(), "#{pane_id}"
        )
        return current.strip() == pane_id

    async def console_agent_focused(self) -> bool:
        result = await self._runner.run(*self._base_argv(), *active_agent_args())
        return bool(result.strip())

    async def console_prefix(self) -> str:
        output = await self._runner.run(
            *self._base_argv(), "show-options", "-Av", "-t", console_target(), "prefix"
        )
        return output.strip()

    async def visible_selection(self) -> SessionId | None:
        if await self.console_zoomed_pane() is not None:
            return None
        return await self.read_selection()

    async def read_selection(self) -> SessionId | None:
        """Read the published selection back, refusing anything that is not a session id.

        `show-options -qv` returns the empty string for an option never set, so an unpublished
        console and a console resting on nothing give the same answer without either caller
        having to know which it is.
        """
        return decode_selection(await self._runner.run(*self._base_argv(), *read_selection_args()))

    async def holds_console_slot(self, pane_id: str) -> bool:
        """Answer the read-side gate from the arrangement, not from a second pane read.

        `pane_arrangement` already reports, per pane, both halves the gate needs — the slot mark
        the pane carries in its own right, and whether the console is the window hosting it. So
        the gate is a filter over a listing this adapter already builds and already tests,
        rather than a new option read whose decoder would be a second place the two facts could
        be spelled. One `list-panes -a` per key press, against a local socket.

        `on_console` is what closes the exchange case: the mark travels with the pane (DEC-038),
        so an exiled projects pane still has one and is no longer shown by the console. A pane
        this listing does not mention at all — an absent server answers with an empty
        arrangement — is not one of ours either, which is the answer `any` gives for free.
        """
        return any(
            pane.pane_id == pane_id and pane.on_console and pane.console_slot is not None
            for pane in await self.pane_arrangement()
        )

    async def focus_pane(self, pane_id: str) -> None:
        await self._runner.run(*self._base_argv(), *focus_pane_args(pane_id))

    async def press_in_console_pane(self, pane_id: str, key: str) -> None:
        """Select one of the console's panes and hand it one function key; the codec checks both."""
        for arguments in console_key_args(pane_id, key):
            await self._runner.run(*self._base_argv(), *arguments)

    async def swap_panes(self, source_pane: str, target_pane: str) -> None:
        """Exchange two panes between their windows, taking neither session with it.

        The one operation here that *moves* an agent rather than reading or writing it, and
        the reason the whole addressing change had to land first: it takes two agent-reaching
        addresses, and a window target on either end exchanges whatever occupies that window
        now. Both go through the codec's `exact_pane_target` (DEC-001, DEC-038).

        It does not decide who is on which end, nor read the console's arrangement — that is
        the composer's, which re-derives the left slot from a position on every call rather
        than remembering a pane id. This method exchanges exactly the two panes it is given.

        Retyped like every other single-target operation: a pane that has gone raises
        `TerminalTargetMissing`, so a composer can tell "already unwound" from a tmux that
        refused. Named for the exchange, not for the console, because nothing about it is
        console-specific.
        """
        try:
            await self._runner.run(*self._base_argv(), *swap_pane_args(source_pane, target_pane))
        except RuntimeError as error:
            raise _target_missing_or(error, f"{source_pane} <-> {target_pane}") from error

    async def _claiming_panes(self, session_id: SessionId) -> tuple[ManagedPane, ...]:
        """Every decoded pane claiming one identity, in listing order.

        Deliberately *before* `inventory`'s one-per-session dedup. That dedup keeps whichever
        line tmux listed first and quarantines the rest as ambiguous evidence for a reader to
        resolve (DEC-020) — the right answer for observation, and the wrong basis for a kill,
        because "listed first" is an ordering, not an identification.
        """
        output = await self._runner.run(*self._base_argv(), "list-panes", "-a", "-F", PANE_FORMAT)
        claiming: dict[str, ManagedPane] = {}
        for _line, decoded in _decoded_lines(output):
            if isinstance(decoded, ManagedPane) and decoded.session_id == session_id:
                seen = claiming.get(decoded.pane_id)
                if seen is None or (_is_home_listing(decoded) and not _is_home_listing(seen)):
                    # The same home-listing preference `inventory` applies, for the same
                    # reason and swept here with it. No caller reads `session_name` off this
                    # except `_following_target`'s legacy branch, and a schema-1 mark cannot
                    # decode under a foreign name anyway — so this is latent rather than
                    # live. It is fixed together because it is the same rule written twice,
                    # and the next reader of one copy should not have to discover the other.
                    claiming[decoded.pane_id] = decoded
        return tuple(claiming.values())

    async def destroy(self, session_id: SessionId) -> None:
        """Destroy one agent by killing the pane it occupies, whatever is hosting it.

        The operation this whole addressing change was ordered around, and the one where
        `kill-session` is not merely imprecise but wrong. Verified on tmux 3.4 (2026-08-19):
        killing a session whose window is **linked into another session** removes the session
        name, exits 0, and leaves the pane — and the agent in it — running. That was a bug
        this method *fixed* rather than merely prevented: the console of the day linked a
        window for every live session, so `kill-session` reported success while the agent kept
        going — a record at ENDED over a live process, exactly what DEC-006 forbids.

        **The console no longer links anything** (Sub-plan 3, Task 2.4 retired the mechanism,
        and an architecture test keeps the verb out of the codec), so that particular producer
        of linked windows is gone. The reason to keep naming the pane is not gone with it, and
        is worth stating so nobody reads the paragraph above as history and simplifies this
        back: an operator can still link a window by hand, `swap-pane` moves an agent's pane
        into a window belonging to a session that is not its own, and `kill-pane` is correct
        under both. It names the pane object, so it reaches the agent wherever it is hosted
        and takes nothing else with it.

        **Which pane, and how much a mark is allowed to say.** A schema-2 mark is the pane's
        own, so it identifies one pane and that pane is killed. A schema-1 mark is
        session-scoped, and tmux's pane → session fallback hands it to *every* pane in that
        session's window — verified: an operator's hand-split pane reports the agent's
        identity, and `split-window -b` puts it first in `list-panes -a`. So an inherited
        mark identifies the **session**, never a pane within it, and picking one of those
        panes would be picking by listing order: a draft of this method did exactly that and
        killed the operator's pane while the agent ran on. Every pane claiming by inheritance
        is therefore killed — the same set `kill-session` would have destroyed, minus its
        inability to reach a linked window.

        `kill-session` survives only for an identity with no decoded pane at all, where
        nothing narrower exists to name and the alternative to a wide kill is not stopping
        the agent.

        **The host side, which the home-side argument does not cover.** Killing a displaced
        pane that is the only one in its *host* window destroys that window's session too —
        tmux drops a session with its last pane, and it does not care that the pane was a
        guest. Once the console holds an agent in a window of its own that would be the
        console itself. It is not this method's to prevent: the console is what knows how many
        panes it has, and the three-pane design is what keeps the count above one.

        **Nothing chases the kill.** Probed: killing a session's last pane destroys the
        session, so the stranded-empty-session the task's second clause guarded against
        cannot exist. The only home session that survives is one still holding another pane —
        once the swap console lands, the projects surface parked there — and removing it
        would destroy a process this service never started.
        """
        try:
            claiming = await self._claiming_panes(session_id)
        except RuntimeError as error:
            raise _target_missing_or(error, f"ra-{session_id}") from error
        owned = [pane.pane_id for pane in claiming if pane.pane_scoped]
        targets = owned or [pane.pane_id for pane in claiming]
        if not targets:
            try:
                await self._runner.run(
                    *self._base_argv(),
                    "kill-session",
                    "-t",
                    exact_session_target(f"ra-{session_id}"),
                )
            except RuntimeError as error:
                raise _target_missing_or(error, f"ra-{session_id}") from error
            return
        # Killing the first may take the window, and so the rest, with it — that is success,
        # not failure. Only a kill that reached nothing at all is worth raising about.
        missing: TerminalTargetMissing | None = None
        killed = False
        for pane_id in targets:
            try:
                await self._runner.run(
                    *self._base_argv(), "kill-pane", "-t", exact_pane_target(pane_id)
                )
                killed = True
            except RuntimeError as error:
                retyped = _target_missing_or(error, f"ra-{session_id}")
                if not isinstance(retyped, TerminalTargetMissing):
                    # Only "already gone" is tolerable here, and only because an earlier kill
                    # can take the window and its siblings with it. Any other failure is a
                    # tmux that did not do what it was told, and swallowing it because some
                    # *other* pane's kill happened to succeed would report a stop that did
                    # not reach the agent — the DEC-006 outcome, arriving through the error
                    # path instead of the targeting one.
                    raise retyped from error
                missing = missing or retyped
        if not killed and missing is not None:
            raise missing

    async def launch(
        self, session_id: SessionId, project_id: ProjectId, profile_id: ProfileId, cwd: Path
    ) -> None:
        """Create a tagged managed session that invokes only the fixed runner module."""
        if not cwd.is_absolute() or not cwd.is_dir():
            raise ValueError("launch working directory must be an existing absolute directory")
        session_name = f"ra-{session_id}"
        target = exact_session_target(session_name)
        await self._runner.run(
            *self._base_argv(),
            "new-session",
            "-d",
            "-s",
            session_name,
            "-c",
            str(cwd),
            *self._runner_argv(session_id),
        )
        # `-p`, so the pane keeps its own copy. `remain-on-exit` is a *window* option, and a
        # window option does not travel with a pane: armed at window scope, an agent swapped
        # into some other window lands unprotected, so its exit destroys the pane outright —
        # no `pane_dead` evidence, nothing for DEC-021's read-only attach to attach to, and
        # the host window losing its last pane takes that session with it. Set on the pane it
        # protects, the flag goes where the agent goes. Verified on tmux 3.4 (2026-08-19) and
        # pinned as Claim 9: a pane-scoped `remain-on-exit` survives `swap-pane` into an
        # unarmed window, and the pane there dies to `pane_dead=1` rather than vanishing.
        await self._runner.run(
            *self._base_argv(), "set-option", "-p", "-t", target, "remain-on-exit", "on"
        )
        # Identity is stamped on the pane and nowhere else, so it travels with the agent and
        # leaves nothing behind for a later occupant of this window to inherit. The option
        # names live in the codec with the builder; this method knows only that it marks.
        for mark in pane_mark_args(session_id, project_id, profile_id):
            await self._runner.run(*self._base_argv(), *mark)

    async def respawn(
        self, session_id: SessionId, project_id: ProjectId, profile_id: ProfileId, cwd: Path
    ) -> None:
        """Replace what runs in one managed pane with the fixed runner, in the same pane.

        `respawn-pane -k` ends the old agent and starts the new one under the same pane id
        (measured 2026-12-17 with OpenCode 2.5.1). The pane keeps its marks, its
        `remain-on-exit` and its place in the console, and no session is ever without a pane.
        """
        if not cwd.is_absolute() or not cwd.is_dir():
            raise ValueError("launch working directory must be an existing absolute directory")
        target = await self._following_target(session_id)
        async with self._keys_for(session_id):
            try:
                await self._runner.run(
                    *self._base_argv(),
                    *("respawn-pane", "-k", "-t", target, "-c", str(cwd)),
                    *self._runner_argv(session_id),
                )
            except RuntimeError as error:
                raise _target_missing_or(error, f"ra-{session_id}") from error

    def _runner_argv(self, session_id: SessionId) -> tuple[str, ...]:
        """The only program a managed pane is ever started with."""
        return (
            sys.executable,
            "-m",
            "remote_agents.adapters.tmux.session_runner",
            str(session_id),
            "--intent-dir",
            str(self._intent_directory),
        )

    async def console_exists(self) -> bool:
        """Ask whether the console session is present; an absent server is a plain no."""
        try:
            await self._runner.run(*self._base_argv(), "has-session", "-t", console_target())
        except RuntimeError as error:
            message = str(error)
            if _reports_absent_server(message) or _reports_absent_target(message):
                return False
            raise
        return True

    async def kill_console(self) -> None:
        """Kill the console session; a console that is already gone is done, not an error.

        **A session target, deliberately, and the split in this class's own docstring is the
        argument.** `destroy` names a pane because it acts on *the agent*, which moves between
        windows and must not be reached through whatever occupies one. This acts on the
        container the owner navigates — and by the time it runs, `ConsoleComposer.close()` has
        already sent any displayed agent home and re-read the arrangement to prove it, so
        there is no agent in this window to miss (DEC-040, DEC-096). It names
        `console_target()` rather than `exact_session_target`, which is why the pane-addressing
        architecture test does not list it: the console is not a managed session and has no
        UUID to parse.

        **`kill-session` is right here even though it was wrong for `destroy`.** That method's
        hazard was a window *linked* into another session, where killing the session removed
        the name and left the pane running. The console links nothing (Sub-plan 3, Task 2.4,
        with an architecture test keeping the verb out of the codec), and its window is its
        own; a displaced agent's pane living there is exactly what `close()` refuses to let
        this see.

        **Only "already gone" is swallowed.** Anything else keeps its type and reaches the
        caller, because the failure that matters for a destructive verb is the inverse of the
        usual one: a swallowed error reports a closed console while it is still standing, and
        `console close` would then flash nothing and exit zero.
        """
        try:
            # tmux 3.4 can terminate its server when a client closes a folded console.
            # Restore this window before destroying it so other managed sessions survive.
            zoomed = await self.console_zoomed_pane()
            if zoomed is not None:
                await self.zoom_console_pane(zoomed, wanted=False)
            await self._runner.run(*self._base_argv(), "kill-session", "-t", console_target())
        except RuntimeError as error:
            message = str(error)
            if _reports_absent_server(message) or _reports_absent_target(message):
                return
            raise

    async def create_console(self, dashboard_command: tuple[str, ...], cwd: Path) -> None:
        """Create the detached console session running the dashboard as window 0.

        The command is the composition root's own program, passed as an argument vector
        rather than assembled here, because which entry point *is* the dashboard is
        composition policy — while everything about the session (name, socket, detachment)
        stays this adapter's closed shape.
        """
        if not dashboard_command:
            raise ValueError("the console needs a dashboard command")
        if not cwd.is_absolute() or not cwd.is_dir():
            raise ValueError("console working directory must be an existing absolute directory")
        await self._runner.run(
            *self._base_argv(),
            "new-session",
            "-d",
            "-s",
            "ra-console",
            "-c",
            str(cwd),
            *dashboard_command,
        )

    async def console_zoomed_pane(self) -> str | None:
        """The pane the console is zoomed onto, or None when it is not zoomed at all.

        None also covers "there is nothing to ask": an absent server and an absent console
        are both honestly "no pane is hiding the others".
        """
        try:
            output = await self._runner.run(*self._base_argv(), *console_zoom_args())
        except RuntimeError as error:
            message = str(error)
            if _reports_absent_server(message) or _reports_absent_target(message):
                return None
            raise
        zoomed, _, pane_id = output.strip().partition("|")
        if zoomed != "1" or not pane_id.startswith("%"):
            return None
        return pane_id

    async def display_message(self, text: str) -> None:
        """Flash one line on the status bar of whatever window the client is on."""
        await self._runner.run(*self._base_argv(), *display_message_args(text))

    async def install_console_binding(
        self,
        key: str,
        action: ConsoleBindingAction,
        command: tuple[str, ...] = (),
        table: ConsoleKeyTable = ConsoleKeyTable.ROOT,
        *,
        reserved_keys: Mapping[str, frozenset[str]] | None = None,
    ) -> None:
        """Install one console binding, on this socket only; the codec validates key and table.

        `reserved_keys` reaches the codec untouched: a function-key forward builds its script
        from it, and every other action ignores it.
        """
        binding = console_binding_args(key, action, command, table, reserved_keys=reserved_keys)
        # list-keys with a key returns no lines for an unbound key. The full
        # listing sees owner bindings even when the owner gave them no note.
        listing = await self._runner.run(*self._base_argv(), "list-keys", "-T", table.value)
        occupied = binding_occupied(listing, table, key)
        if occupied and key not in await self.tagged_console_bindings(table):
            await self.display_message(f"Shortcut {key} already has a custom tmux binding.")
            return
        await self._runner.run(*self._base_argv(), *binding)

    async def tagged_console_bindings(self, table: ConsoleKeyTable) -> frozenset[str]:
        """The keys in one table whose binding carries the console's note prefix (BL-096)."""
        output = await self._runner.run(*self._base_argv(), *console_bindings_listing_args(table))
        return parse_tagged_bindings(output)

    async def remove_console_binding(self, table: ConsoleKeyTable, key: str) -> None:
        """Unbind one key from one table, on this socket only; the codec validates the key."""
        await self._runner.run(*self._base_argv(), *console_unbinding_args(table, key))

    def _base_argv(self) -> tuple[str, str, str]:
        """Return the only valid tmux server selector for this adapter."""
        return ("tmux", "-L", self._socket_name)

    @property
    def intent_directory(self) -> Path:
        """Return the adapter-owned private directory supplied to the fixed runner."""
        return self._intent_directory
