"""The one message a restart that lost the tmux server sends: what came back, and what did not.

`♻️ <b>Resumed 2 sessions after restart</b>`, then one subject per session: a resumed one, with
why after ` — ` where it was not nudged, and under `Not resumed:` the others, each saying why.
Nothing at all when nothing was interrupted. This is the notice DEC-127 amends DEC-031 for: one
per restart, about sessions that are live again.

The rollover notices' shape (`rollover_notifications.py`): sent apart from the live view, at once
when the bot is attached, else held until it attaches -- the pass runs beside polling, so it can
finish either side of that -- and given up with one journal line after `_GIVE_UP_AFTER`.
**Escaped here, once** (DEC-014): the project's name reaches a surface that parses HTML.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from html import escape

from telegram.constants import ParseMode

from remote_agents.adapters.telegram.flood import FloodGate
from remote_agents.adapters.telegram.grammar import notice
from remote_agents.adapters.telegram.labels import MARKS, AgentIcons
from remote_agents.adapters.telegram.notifications import session_subject
from remote_agents.application.interrupted_resume import (
    DEFERRED,
    IN_DOUBT,
    NOT_NUDGED,
    ResumeReport,
)
from remote_agents.application.permission_apply import PERMISSIONS_HELD
from remote_agents.ports.interrupted_resumes import RESUMED, SKIPPED

_LOG = logging.getLogger(__name__)

#: How long a refused notice is tried again before it is given up, as the rollovers' are.
_GIVE_UP_AFTER = timedelta(minutes=10)

#: Why a session was not resumed, in words: one entry per reason the pass can write
#: (`ResumeSkip` and the pass's own `skipped:` outcomes). A reason missing here is shown as
#: itself, so a test walks both sources against this table.
_WHY_SKIPPED = {
    "not-resumable": "this agent cannot resume a conversation",
    "handed-off": "it had handed its work to a successor",
    "not-adopted": "its rollover had not been accepted; the session it was taking over came back",
    "already-open": "its conversation is already open",
    "no-conversation": "no conversation was recorded for it",
    "not-held": "the program its profile now runs does not hold its conversation",
    "superseded": "a newer session had already opened its conversation",
    "pane_unavailable": "its existing session pane could not be verified; resume is on hold",
    "folder_unavailable": "its saved folder is unavailable or no longer belongs to its project",
    "worktree_removed": "its worktree was removed",
    "folder_bound": "it works in a folder outside its project, which a resume cannot reopen",
    "interrupted": "an earlier start may have resumed it part-way; check its sessions",
    "launch_error": "the resume failed, perhaps part-way; check its sessions",
    "launch_failed": "the resumed session did not start",
}

#: Why a resumed session was not nudged, in words: one entry per value the nudge can end on --
#: every `PromptReason` a refused send names, every `DeliveryVerdict` it falls back to, and the
#: pass's own `not_ready` and `stopping`. A reason missing here is shown as itself, so a test
#: walks those sources against this table.
_WHY_NOT_NUDGED = {
    PERMISSIONS_HELD: "its permissions could not be applied",
    IN_DOUBT: "it may have moved to another conversation just before; check it",
    "dialog": "a dialog was showing",
    "menu": "a menu was showing",
    "not_ready": "the agent was not ready in time",
    "unconfirmed": "the message may not have landed",
    "submit_not_seen": "the message may not have been submitted",
    "draft_not_seen": "the message was not seen in its input",
    "timeout": "typing it took too long",
    "stopping": "the service was stopping",
    "composing": "its input already held text",
    "busy": "the agent was busy",
    "busy_on_screen": "the agent was busy",
    "turn_running": "the agent was busy",
    "turn_survived": "its turn was still running",
    "no_turn": "its turn had ended",
    "cannot_steer": "the message could not go into the running turn",
    "keys_busy": "someone else was typing into it",
    "not_confirmed": "the agent did not confirm that it took the message",
    "mode_changing": "its permissions were being changed",
    "preset_pending": "its permissions were not back yet",
    "preset_failed": "its permissions could not be applied",
    "generation_unverified": "it was not verified that it runs Grok",
    "not_running": "the resumed session was not running",
    "stuck_pane": "its pane showed a question that was no longer waiting",
    "no_composer": "this agent has no input to type into",
    "unrecognised": "its screen was not recognised",
    "tmux_error": "tmux failed before anything was typed",
    "shell": "the message would have run as a shell command",
    "empty": "there was nothing to type",
    "refused": "the message was refused",
}


def restart_message(
    reports: tuple[ResumeReport, ...],
    *,
    unchecked: int,
    project_name: Callable[[str], str],
    icons: AgentIcons = AgentIcons(),
) -> str:
    """The notice for one restart, or nothing when there is nothing to tell."""

    def label(report: ResumeReport) -> str:
        record = report.record
        return session_subject(icons, record, project_name(str(record.project_id)))

    resumed = [report for report in reports if report.outcome.startswith(f"{RESUMED}:")]
    lines: list[str] = []
    for report in resumed:
        line = label(report)
        if f"; {NOT_NUDGED}:" in report.outcome:
            line = f"{line} — not told to carry on: {_not_nudged(report.outcome)}"
        lines.append(line)
    not_resumed = [
        f"{label(report)} — {_skipped(report.outcome)}"
        for report in reports
        if not report.outcome.startswith(f"{RESUMED}:")
    ]
    if resumed:
        noun = "session" if len(resumed) == 1 else "sessions"
        headline = f"Resumed {len(resumed)} {noun} after restart"
        if not_resumed:
            lines.append("Not resumed:")
    elif not_resumed:
        headline = "Not resumed after restart"
    else:
        headline = "Nothing resumed after restart"
    lines.extend(not_resumed)
    if unchecked:
        noun = "session" if unchecked == 1 else "sessions"
        lines.append(
            f"Could not tell whether {unchecked} {noun} lost their panes in a restart; "
            "none were resumed."
        )
    return notice(MARKS["settings.recovery"].glyph, headline, *lines) if lines else ""


def _skipped(outcome: str) -> str:
    if outcome == DEFERRED:
        return "it will be tried again at the next start"
    reason = outcome.removeprefix(f"{SKIPPED}:")
    return _WHY_SKIPPED.get(reason, escape(reason))


def _not_nudged(outcome: str) -> str:
    reason = outcome.rpartition(f"; {NOT_NUDGED}:")[2]
    return _WHY_NOT_NUDGED.get(reason, escape(reason))


class RestartNotifier:
    """Send the restart notice apart from the live view, holding it until it is delivered."""

    def __init__(
        self,
        *,
        view: object,
        project_name: Callable[[str], str],
        flood: FloodGate | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        icons: AgentIcons = AgentIcons(),
    ) -> None:
        self._view = view
        self._icons = icons
        self._project_name = project_name
        self._flood = flood if flood is not None else FloodGate()
        self._now = now
        self._bot: object | None = None
        self._pending: list[str] = []
        self._refused_since: datetime | None = None
        self._sending = asyncio.Lock()

    @property
    def pending(self) -> tuple[str, ...]:
        return tuple(self._pending)

    def attach(self, bot: object) -> None:
        self._bot = bot

    async def notify(self, reports: tuple[ResumeReport, ...], unchecked: int) -> None:
        """Queue the restart's notice and send what is outstanding. Never raises."""
        text = restart_message(
            reports, unchecked=unchecked, project_name=self._project_name, icons=self._icons
        )
        if text:
            self._pending.append(text)
        await self.pass_once()

    async def pass_once(self) -> None:
        """Send what is outstanding, stopping at a flood hold or a refusal."""
        if self._bot is None:
            return
        async with self._sending:
            while self._pending:
                if self._flood.held():
                    return
                try:
                    await self._view.send_apart(  # type: ignore[attr-defined]
                        self._bot, {"text": self._pending[0], "parse_mode": ParseMode.HTML}
                    )
                except Exception:
                    now = self._now()
                    self._refused_since = self._refused_since or now
                    if now - self._refused_since >= _GIVE_UP_AFTER:
                        _LOG.warning("the restart notice was refused for 10 minutes; dropped")
                        self._pending.pop(0)
                        self._refused_since = None
                    return
                self._pending.pop(0)
                self._refused_since = None
