"""Machine settings and host Remote Control screens."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from html import escape
from operator import not_
from typing import Protocol

from remote_agents.adapters.telegram.callbacks import (
    model_entity,
    permission_entity,
    split_model_entity,
    split_permission_entity,
)
from remote_agents.adapters.telegram.labels import MARKS
from remote_agents.adapters.telegram.presenters import Button, RenderedMessage
from remote_agents.adapters.telegram.screen import ScreenActions
from remote_agents.adapters.telegram.screen import reply_arguments as _reply_arguments
from remote_agents.application.backend import Backend
from remote_agents.application.early_reset_setting import (
    EARLY_RESET_LABELS,
    EARLY_RESET_TITLE,
    next_early_reset_notice,
)
from remote_agents.application.errors import DuplicateCommandError
from remote_agents.application.host_remote_control import (
    HOST_REMOTE_CONTROL_LABELS,
    OPENCODE_PAIRING_GRANT_NOTE,
    OPENCODE_PAIRING_LOCAL_ONLY_NOTE,
    OPENCODE_PAIRING_SCOPE,
    OPENCODE_PAIRING_STATE_NOTES,
    OPENCODE_PAIRING_TITLE,
    HostRemoteControlCommand,
    PairingAction,
    first_profile,
    host_remote_control_directions,
    host_remote_control_explanation,
    host_remote_control_timed_word,
    opencode_pairing_action_label,
    opencode_pairing_line,
    opencode_pairing_offer_text,
    opencode_pairing_refusal_text,
    opencode_pairing_result_text,
    opencode_pairing_state_key,
    pair_available,
    pairing_profile,
)
from remote_agents.application.limit_accounts import (
    KEY_IN_CONSOLE,
    LimitAccountSetting,
    account_state,
    key_in_use,
    state_word,
    switched_accounts,
)
from remote_agents.application.model_defaults import (
    MODEL_EFFORT_TITLE,
    stored_choice,
)
from remote_agents.application.permission_presets import (
    PERMISSION_EFFECT,
    PERMISSION_INHERIT_LABEL,
    PERMISSION_TITLE,
    permission_label,
)
from remote_agents.application.provider_settings import (
    RemoteControlDefaultSetting,
    next_choice,
    press_label,
)
from remote_agents.application.remote_control_default import (
    REMOTE_CONTROL_DEFAULT_LABELS,
    next_remote_control_default,
    remote_control_default_by_hand,
    remote_control_default_press,
)
from remote_agents.application.restart_resume_setting import (
    RESTART_RESUME_LABELS,
    RESTART_RESUME_TITLE,
)
from remote_agents.application.resume_setting import RESUME_LABELS, RESUME_TITLE
from remote_agents.application.rollover_setting import ROLLOVER_LABELS, ROLLOVER_TITLE
from remote_agents.application.settings_sections import (
    SECTION_TITLES,
    SectionKey,
    settings_sections,
)
from remote_agents.domain.models import ProfileId
from remote_agents.domain.remote_control import (
    HostConnection,
    HostRemoteControlStatus,
    RemoteControlDefault,
    RemoteControlState,
)
from remote_agents.ports.host_pairing import PairingFailure
from remote_agents.ports.host_remote_control import CodexRemoteControlBusy
from remote_agents.ports.limit_account import AccountId

PAIRING_TITLE = OPENCODE_PAIRING_TITLE

#: The Telegram button words for each shared action. The action set and order come from
#: `opencode_pairing_actions`; only the surface's wording lives here (DEC-043).
_PAIRING_ACTION_LABELS: dict[PairingAction, str] = {
    action: opencode_pairing_action_label(action) for action in PairingAction
}

#: The question buttons an older bot drew (`pair.<action>.ask`, and `pair.remote` before
#: those). No question exists since DEC-169, so a press on one redraws the action list, whose
#: buttons act, and changes nothing itself.
_PAIRING_OLD_ASKS = frozenset(
    {
        "pair.remote",
        "pair.start.ask",
        "pair.stop.ask",
        "pair.local.ask",
        "pair.remote.ask",
        "pair.route.ask",
        "pair.revoke.ask",
    }
)

#: The press handled here. The two link actions are not: `PrivateBotBoundary.callback` sends a
#: link apart from the live view (`_send_pairing_link`), so `pair.link` and `pair.remote.yes`
#: never reach this table. Today's buttons carry `pair.<action>.run`; the `.confirm` strings
#: are the ones an older bot's confirmation buttons carried, kept so such a button still acts
#: as it said it would -- under the same state-key check, so one drawn against an older state
#: is refused. A screen drawn now never mints a `.confirm` (DEC-169: there is no question).
_PAIRING_PRESS_ACTIONS: dict[str, PairingAction] = {
    "pair.start.run": PairingAction.START_SERVICE,
    "pair.stop.run": PairingAction.STOP_SERVICE,
    "pair.route.run": PairingAction.DISABLE_ROUTE,
    "pair.revoke.run": PairingAction.REVOKE_CLIENTS,
    "pair.start.confirm": PairingAction.START_SERVICE,
    "pair.stop.confirm": PairingAction.STOP_SERVICE,
    "pair.route.confirm": PairingAction.DISABLE_ROUTE,
    "pair.revoke.confirm": PairingAction.REVOKE_CLIENTS,
}

_PAIRING_PRESS_CALLBACKS: dict[PairingAction, str] = {
    PairingAction.START_SERVICE: "pair.start.run",
    PairingAction.STOP_SERVICE: "pair.stop.run",
    PairingAction.PAIR_LOCAL: "pair.link",
    PairingAction.PAIR_REMOTE: "pair.remote.yes",
    PairingAction.DISABLE_ROUTE: "pair.route.run",
    PairingAction.REVOKE_CLIENTS: "pair.revoke.run",
}

#: The host direction a press sets. `host.remote.set` is today's button; `host.remote.confirm`
#: is the one an older bot drew under its question, and it acts the same way, on the same
#: fresh re-read. A screen drawn now never mints it.
_HOST_DIRECTION_PRESSES = frozenset({"host.remote.set", "host.remote.confirm"})

_HOST_CONNECTION_WORDS: dict[HostConnection, str] = {
    HostConnection.CONNECTED: "on",
    HostConnection.CONNECTING: "on, still connecting",
    HostConnection.DISABLED: "off",
    HostConnection.DAEMON_ABSENT: "unknown, no daemon is running",
    HostConnection.ERRORED: "on, but the link is broken",
    HostConnection.UNREACHABLE: "unknown, nothing could be read",
}
"""The one-line reading of this machine, for the status line both screens share.

Six words for six connections, and no two the same. The two pairs that are easiest to
collapse are the two that must not be:

* `DAEMON_ABSENT` is not `off`. The domain says why in its own words -- the enrollment
  outlives the process that serves it, so a host whose flag is on with its daemon down is one
  daemon start from reachable, and "off" is the direction of wrongness an owner acts on by
  not acting.
* `UNREACHABLE` is not `ERRORED`. One is the daemon reporting its own broken link; the other
  is this project never having reached `codex` at all.

The words themselves are this surface's (DEC-043) -- only the title and the direction labels
come from `application`, because those are what the two surfaces must spell identically.
"""

_HOST_CONNECTION_EXPLANATIONS: dict[HostConnection, str] = {
    HostConnection.CONNECTED: (
        "This machine is enrolled and a codex daemon is running to serve it. Whether the "
        "link to OpenAI is healthy right now is not something this can see."
    ),
    HostConnection.CONNECTING: (
        "The setting has taken and the link to the relay is still settling."
    ),
    HostConnection.DISABLED: "This machine is not enrolled, so no phone can reach it.",
    HostConnection.DAEMON_ABSENT: (
        "The setting is on, but no codex daemon is running here to serve it, so no phone "
        "can reach this machine right now. Start a codex session, or press on again, and "
        "it becomes reachable -- which is why this is not shown as off."
    ),
    HostConnection.ERRORED: (
        "The codex daemon answered, and reported that its own link to the relay is broken."
    ),
    HostConnection.UNREACHABLE: (
        "Nothing could be read, so nothing is known -- and this is deliberately not shown "
        "as off. Either codex did not answer (it may not be installed here, and only "
        "OpenAI's standalone build can *start* a daemon), or the file codex keeps this "
        "setting in could not be read. Sessions launched by any build can still attach to "
        "a daemon once one is running."
    ),
}
"""The sentence under the reading, which is where a non-expert learns what to do next.

`UNREACHABLE` names the missing program on purpose. Before this member existed the surface
rendered "errored" for a host where `codex` was simply not installed, and an owner could
press the toggle forever without ever being told that.
"""


def _host_entity(profile_id: ProfileId, direction: RemoteControlState) -> str:
    """What a direction button carries: whose switch it is, and which way."""
    return f"{profile_id}|{direction.value}"


def _host_direction(entity_id: str) -> RemoteControlState | None:
    """The direction a host token carries, or `None` for anything that is not one.

    `UNKNOWN` is a member of the enum and is refused here rather than at the command, which
    raises `ValueError`: a token minted before a deploy is still live (DEC-011), so this
    boundary answers an entity it no longer draws with a sentence rather than a traceback.
    """
    direction = entity_id.rpartition("|")[2]
    if direction not in {RemoteControlState.ACTIVE.value, RemoteControlState.INACTIVE.value}:
        return None
    return RemoteControlState(direction)


def available_sections(backend: Backend) -> tuple[tuple[str, str, bool], ...]:
    """The shared sections the bot draws. Availability comes from wiring; opening the menu never
    reads a provider."""
    return tuple(
        (section.key.value, section.title, section.wired)
        for section in settings_sections(backend)
        if not section.console_only
    )


#: What every limits row's button carries since 0.98.0: the account and the value shown, as
#: `<account id>|<value>`. One action for them all, so a new account needs none of its own.
_LIMITS_STEP = "settings.limits.step"


@dataclass(frozen=True, slots=True)
class _OldLimitsActions:
    """The callback actions one limits switch's buttons carried before 0.98.0.

    `ask` opened the row's question, and is answered with the group. `set` writes the value its
    entity names. `advance`, where present, writes the value after the one its button showed,
    which its entity names; an older button names the agent, as `entity`.
    """

    ask: str
    set: str
    entity: str
    advance: str | None = None


#: The switches whose actions do not follow the rule below, by config key. A Settings message
#: already on the owner's phone keeps its buttons across an upgrade -- `callback_states` answers
#: a token by its action string, whatever code minted it -- so nothing mints these any more and
#: every one is still answered. Never edit an entry: a renamed string is a dead button on a
#: message already sent.
_OLD_LIMITS_ACTIONS: dict[str, _OldLimitsActions] = {
    "claude_limits_source": _OldLimitsActions(
        ask="settings.limits.claude_limits_source.ask",
        set="settings.limits.claude_limits_source.set",
        entity="claude",
        advance="settings.limits_source",
    ),
    "cursor_limits_source": _OldLimitsActions(
        ask="settings.cursor_limits.ask", set="settings.cursor_limits.set", entity="cursor"
    ),
    "opencode_limits_source": _OldLimitsActions(
        ask="settings.opencode_limits.ask", set="settings.opencode_limits.set", entity="opencode"
    ),
}


def _old_limits_actions(setting: LimitAccountSetting) -> _OldLimitsActions:
    """The actions a switch's older buttons carry: the ones above, otherwise a pair named by its
    config key, which the `[limits]` table keeps unique."""
    key = setting.spec.config_key
    return _OLD_LIMITS_ACTIONS.get(key) or _OldLimitsActions(
        ask=f"settings.limits.{key}.ask", set=f"settings.limits.{key}.set", entity=key
    )


def _host_word(status: HostRemoteControlStatus) -> str:
    """The word for a reading. One with a reason of its own is only *unknown*, as on the console:
    the reason is drawn under it, and may say what was read."""
    return "unknown" if status.reason else _HOST_CONNECTION_WORDS[status.connection]


def _remote_default_action(setting: RemoteControlDefaultSetting) -> str:
    """`settings.<profile id>`: the rule that gives Claude's row the `settings.claude` it
    minted in v0.84.2, so a message already sent keeps its button."""
    return f"settings.{setting.profile_id}"


#: What a button that steps on from its value carried before 0.96.1: no value to compare.
_NAMES_NO_VALUE = "service"


def _shown(value: object) -> str:
    """The value a row shows, as its button carries it."""
    return str(value).lower()


class _ChoicePort[T](Protocol):
    async def read(self) -> T: ...
    async def write(self, value: T) -> None: ...


async def _read_value[T](
    title: str, read: Callable[[], Awaitable[T]] | None, lines: list[str], observed: T | None = None
) -> T | None:
    """Keep the other controls usable when one provider cannot supply its reading."""
    if read is None:
        lines.extend(("", f"{escape(title)} is unavailable."))
        return None
    if observed is not None:
        return observed
    try:
        return await read()
    except Exception:
        lines.extend(("", f"{escape(title)} could not be read."))
        return None


class SettingsScreens(ScreenActions):
    @staticmethod
    def _host_reading(status: HostRemoteControlStatus) -> str:
        """The reading itself: a word for the connection, and the daemon's name for the host.

        `server_name` is provider-supplied text this project did not decode, so it passes the
        presentation boundary's encoder before it reaches a message (DEC-014) -- the same rule
        every project name and captured line on this surface obeys. Escaped whole rather than
        in the one part that needs it, because the escape is a property of the boundary and not
        a judgement made string by string.
        """
        reading = host_remote_control_timed_word(_host_word(status), status)
        if status.server_name:
            reading = f"{reading} ({status.server_name})"
        return escape(reading)

    async def pairing_reply(self, notice: str = "") -> RenderedMessage:
        """OpenCode's verified host pairing: status, reachability, scope, and every action
        with what its one press does.

        Each action acts on its press (DEC-169, superseding DEC-163 and DEC-164), so the list
        is the warning: each entry names the action's consequence, and the sessions and
        working turns it interrupts, before anything is pressed. Each button carries the
        state key of the proposal it was drawn from, and the press is refused `STALE_STATE`
        when the service or its sessions no longer match what this screen showed.
        """
        pairing = self.backend.host_pairing
        if pairing is None:
            return self._message("OpenCode pairing is unavailable on this host.")
        reading, proposals = await pairing.offered()
        lines = [
            f"<b>{escape(OPENCODE_PAIRING_TITLE)}</b>",
            f"<code>{escape(opencode_pairing_line(reading))}</code>",
        ]
        if notice:
            lines.append(escape(notice))
        lines.extend(
            (
                escape(OPENCODE_PAIRING_STATE_NOTES[reading.state]),
                "",
                escape(OPENCODE_PAIRING_SCOPE),
                escape(OPENCODE_PAIRING_LOCAL_ONLY_NOTE),
                escape(OPENCODE_PAIRING_GRANT_NOTE),
            )
        )
        if proposals:
            lines.extend(
                ("", "Each button acts on one press:")
                + tuple(f"• {escape(opencode_pairing_offer_text(p))}" for p in proposals)
            )
        rows = tuple(
            (
                Button(
                    _PAIRING_ACTION_LABELS[proposal.action],
                    self._callback(
                        _PAIRING_PRESS_CALLBACKS[proposal.action],
                        opencode_pairing_state_key(proposal),
                        mutation=True,
                    ),
                ),
            )
            for proposal in proposals
        )
        return self._message(
            "\n".join(lines),
            rows,
            back=self._callback("settings.section", "remote"),
            back_label="‹ Back to Remote Control",
        )

    async def pairing_action_reply(
        self, action: str, token: str = "", message_id: int = 0, snapshot: str = ""
    ) -> RenderedMessage:
        """Act on one press of a listed transition, once, and redraw the list.

        The token is claimed first, so a redelivery acts on nothing. The press is then held
        against the state key its button was drawn with: a service or a set of sessions that
        changed since is refused `STALE_STATE`, and nothing runs.
        """
        pairing = self.backend.host_pairing
        chosen = _PAIRING_PRESS_ACTIONS.get(action)
        if pairing is None:
            return self._message("OpenCode pairing is unavailable on this host.")
        if chosen is None:
            return await self.pairing_reply()
        if not self.callbacks.claim_mutation(
            token,
            owner_id=self.owner_user_id,
            chat_id=self.owner_chat_id,
            message_id=message_id,
        ):
            return self._message("That action has already run.")
        proposal = await pairing.propose(chosen)
        if not snapshot or snapshot != opencode_pairing_state_key(proposal):
            return await self.pairing_reply(
                notice=opencode_pairing_refusal_text(PairingFailure.STALE_STATE)
            )
        if not proposal.allowed:
            return await self.pairing_reply(notice=opencode_pairing_result_text(proposal))
        try:
            outcome = await pairing.confirm(proposal, idempotency_key=token, confirmed=True)
        except DuplicateCommandError:
            return self._message("That action has already run.")
        except Exception:
            return await self.pairing_reply(notice="The shared service did not confirm the change.")
        return await self.pairing_reply(notice=opencode_pairing_result_text(outcome))

    def _host_unavailable(self) -> RenderedMessage:
        """What a composition that declared no host capability answers, at every door."""
        return self._message("Remote Control for this machine is unavailable.")

    def _host_profile(self, entity_id: str) -> ProfileId | None:
        """The agent whose switch a host button names, or None for one that is not wired.

        A button an older bot drew names no agent. The one switch there was then is the one that
        pairs a phone, so such a button is that one's and never another's.
        """
        switches = self.backend.host_remote_controls
        named = entity_id.partition("|")[0]
        if named in {"host", RemoteControlState.ACTIVE.value, RemoteControlState.INACTIVE.value}:
            return pairing_profile(switches)
        return next((profile for profile in switches if str(profile) == named), None)

    def _host_remote_screen(
        self, profile_id: ProfileId, status: HostRemoteControlStatus
    ) -> RenderedMessage:
        """The reading, what it means, and the direction (or directions) still worth offering.

        One button per direction the policy returns, which is one for a host whose connection
        the daemon stated and both where it could not be read -- `ERRORED` and `UNREACHABLE`
        both leave the true setting unknown, and pressing a direction is how the owner finds
        out whether it still will not take.
        """
        spec = self.backend.host_remote_controls[profile_id].spec
        directions = host_remote_control_directions(status)
        # One press acts (DEC-169, OD-19): each direction button is the change itself, a
        # one-shot token, and what it costs is said here, above it, before the press.
        buttons = tuple(
            Button(
                f"{MARKS['settings.remote'].glyph} {HOST_REMOTE_CONTROL_LABELS[direction]}",
                self._callback(
                    "host.remote.set", _host_entity(profile_id, direction), mutation=True
                ),
            )
            for direction in directions
        )
        cautions = "".join(
            f"\n\n<b>{escape(HOST_REMOTE_CONTROL_LABELS[direction])}</b>: "
            f"{escape(spec.cautions[direction])}"
            for direction in directions
        )
        # Pairing sits behind its own predicate rather than beside the directions: a code
        # minted with no live link expires unused, which reads as a broken feature rather
        # than as an action that was never offered. `mutation=True` because the token it
        # mints is the idempotency key the request will carry.
        if pair_available(status, spec):
            buttons += (
                Button(
                    f"{MARKS['settings.remote'].glyph} Pair a phone",
                    self._callback("host.remote.pair", str(profile_id), mutation=True),
                ),
            )
        explanation = host_remote_control_explanation(status, spec, _HOST_CONNECTION_EXPLANATIONS)
        note = f"\n{escape(status.note)}" if status.note else ""
        return self._message(
            f"<b>{escape(spec.title)}</b>\n"
            f"<code>{self._host_reading(status)}</code>{note}\n"
            f"{escape(explanation)}{cautions}",
            (buttons,) if buttons else (),
            back=self._callback("settings.section", "remote"),
            back_label="‹ Back to Remote Control",
        )

    async def host_reply(self, entity_id: str = "") -> RenderedMessage:
        """Read one agent's switch and draw it. No claim and no confirmation -- it is a read.

        With no agent named, the one a door with room for one opens (`first_profile`).
        """
        switches = self.backend.host_remote_controls
        profile_id = self._host_profile(entity_id) if entity_id else first_profile(switches)
        if profile_id is None:
            return self._host_unavailable()
        return self._host_remote_screen(profile_id, await switches[profile_id].status())

    async def _host_remote_control_act_reply(
        self, entity_id: str, token: str, message_id: int
    ) -> dict[str, object]:
        """Flip this machine once, for this exact press, and draw what it now reads.

        **The token is the idempotency key.** It is minted fresh by the host screen that drew
        this button, so each press carries its own -- which matters more here than
        for the pane: a toggle that ends in a broken reading has still burned its key, so a
        reused one would make the retry unavailable rather than merely redundant.

        `claim_mutation` is what stops a redelivered callback from acting twice, and it is
        claimed *after* the capability check for the reason `_launch_reply` gives: spending the
        one-shot on a press that could never have worked answers the retry with "already run".
        """
        profile_id = self._host_profile(entity_id)
        if profile_id is None:
            return _reply_arguments(self._host_unavailable())
        control = self.backend.host_remote_controls[profile_id]
        direction = _host_direction(entity_id)
        if direction is None:
            return _reply_arguments(self._message("That Remote Control request is incomplete."))
        if not self.callbacks.claim_mutation(
            token,
            owner_id=self.owner_user_id,
            chat_id=self.owner_chat_id,
            message_id=message_id,
        ):
            return _reply_arguments(self._message("That action has already run."))
        try:
            status = await control.set_state(HostRemoteControlCommand(direction, token))
        except CodexRemoteControlBusy:
            # A Codex session was still starting for the whole wait, and a change now would
            # restart the daemon under it (BL-037). Nothing was run.
            return _reply_arguments(
                self._message(
                    "A Codex session is still starting, so Remote Control was not changed. "
                    "Try again in a moment."
                )
            )
        # The reading the host now reports, not the direction that was asked for. A screen
        # claiming the press succeeded would be asserting something this layer cannot see --
        # the service answers a failed enable with a reading rather than an exception, and
        # that reading is exactly what the owner needs in order to decide what to do next.
        return _reply_arguments(self._host_remote_screen(profile_id, status))

    def root(self, notice: str = "") -> RenderedMessage:
        lines = ["<b>Settings</b>", "Choose what to configure on this machine."]
        if notice:
            lines.append(notice)
        rows = []
        for section, title, available in available_sections(self.backend):
            if not available:
                lines.append(f"{title} is unavailable.")
            elif section == SectionKey.PERMISSIONS:
                rows.append(
                    (Button(title, self._callback("settings.permissions.open", "default")),)
                )
            else:
                rows.append((Button(title, self._callback("settings.section", section)),))
        return self._message("\n\n".join(lines), tuple(rows))

    def _group(self, lines, rows) -> RenderedMessage:
        return self._message(
            "\n".join(lines),
            tuple(rows),
            back=self._callback("settings.open", "default"),
            back_label="‹ Back to Settings",
        )

    async def remote(
        self, landed: Mapping[ProfileId, RemoteControlDefault] | None = None
    ) -> RenderedMessage:
        lines = [f"<b>{SECTION_TITLES[SectionKey.REMOTE]}</b>"]
        rows: list[tuple[Button, ...]] = []
        switches = self.backend.host_remote_controls
        defaults = self.backend.remote_control_defaults
        subjects = (*defaults.values(), *switches.values())
        summaries = [escape(subject.spec.summary) for subject in subjects if subject.spec.summary]
        if summaries:
            lines.append(" ".join(summaries))
        for setting in defaults.values():
            current = await _read_value(
                setting.title, setting.port.read, lines, (landed or {}).get(setting.profile_id)
            )
            if current is not None:
                held = f"{setting.title}: {REMOTE_CONTROL_DEFAULT_LABELS[current]}"
                press = remote_control_default_press(setting.spec, current)
                if press:
                    lines.append(escape(f"{held}. {press}"))
                rows.append(
                    (
                        Button(
                            f"{MARKS['settings.remote'].glyph} {held}",
                            # The value the press writes: the other surface may have written since.
                            self._callback(
                                _remote_default_action(setting),
                                next_remote_control_default(current, setting.spec.states).value,
                                mutation=True,
                            ),
                        ),
                    )
                )
        for profile_id, switch in switches.items():
            title = switch.spec.title
            status = await _read_value(title, switch.status, lines)
            if status is not None:
                rows.append(
                    (
                        Button(
                            f"{MARKS['settings.remote'].glyph} {title}: "
                            f"{host_remote_control_timed_word(_host_word(status), status)}",
                            self._callback("host.remote.open", str(profile_id)),
                        ),
                    )
                )
        pairing = self.backend.host_pairing
        if pairing is not None:
            reading = await _read_value(OPENCODE_PAIRING_TITLE, pairing.reading, lines)
            if reading is not None:
                rows.append(
                    (
                        Button(
                            f"{MARKS['settings.remote'].glyph} {opencode_pairing_line(reading)}",
                            self._callback("pair.open", "pair"),
                        ),
                    )
                )
        return self._group(lines, rows)

    async def limits(
        self,
        landed: Mapping[AccountId, str] | None = None,
        early_reset: str | None = None,
    ) -> RenderedMessage:
        """One row for each account with a switch, in their order, then the early-reset row.

        `landed` carries a value a press just read back, so the redraw does not read it twice.
        """
        lines = [f"<b>{SECTION_TITLES[SectionKey.LIMITS]}</b>"]
        rows: list[tuple[Button, ...]] = []
        for setting in switched_accounts(self.backend.limit_accounts):
            spec = setting.spec
            chosen = await _read_value(
                spec.title, setting.port.read, lines, (landed or {}).get(setting.account)
            )
            if chosen is not None:
                # What the press writes, drawn before it: the button names only the value held.
                lines.append(
                    f"{escape(spec.title)} — a press sets: "
                    f"<i>{escape(press_label(spec, chosen))}</i>"
                )
                word = spec.labels.get(chosen, chosen)
                if setting.keys is not None:
                    # Whose key it is, and where one is entered: never here (DEC-200).
                    state = await account_state(setting, chosen)
                    word = state_word(setting, state)
                    lines.append(
                        escape(f"{key_in_use(state.held)}. {KEY_IN_CONSOLE.format(row=spec.row)}")
                    )
                rows.append(
                    (
                        Button(
                            f"{MARKS['settings.limits'].glyph} {spec.title}: {word}",
                            self._callback(
                                _LIMITS_STEP,
                                f"{setting.account}|{_shown(chosen)}",
                                mutation=True,
                            ),
                        ),
                    )
                )
        early_choice = self.backend.early_reset_notice
        chosen_early = await _read_value(
            EARLY_RESET_TITLE,
            early_choice.read if early_choice is not None else None,
            lines,
            early_reset,
        )
        if chosen_early is not None:
            rows.append(
                (
                    Button(
                        f"{MARKS['settings.limits'].glyph} {EARLY_RESET_TITLE}: "
                        f"{EARLY_RESET_LABELS.get(chosen_early, chosen_early)}",
                        self._callback("settings.early_reset", _shown(chosen_early), mutation=True),
                    ),
                )
            )
        return self._group(lines, rows)

    async def recovery(
        self,
        resume: bool | None = None,
        resume_interrupted: bool | None = None,
        rollover: bool | None = None,
    ) -> RenderedMessage:
        mark = MARKS["settings.recovery"].glyph
        lines = [f"<b>{SECTION_TITLES[SectionKey.RECOVERY]}</b>"]
        rows: list[tuple[Button, ...]] = []
        switch = self.backend.resume_after_limit
        chosen_resume = await _read_value(
            RESUME_TITLE, switch.read if switch is not None else None, lines, resume
        )
        if chosen_resume is not None:
            rows.append(
                (
                    Button(
                        f"{mark} {RESUME_TITLE}: {RESUME_LABELS[chosen_resume]}",
                        self._callback(
                            "settings.resume_after_limit", _shown(chosen_resume), mutation=True
                        ),
                    ),
                )
            )
        restart_switch = self.backend.resume_interrupted
        chosen_restart = await _read_value(
            RESTART_RESUME_TITLE,
            restart_switch.read if restart_switch is not None else None,
            lines,
            resume_interrupted,
        )
        if chosen_restart is not None:
            rows.append(
                (
                    Button(
                        f"{mark} {RESTART_RESUME_TITLE}: {RESTART_RESUME_LABELS[chosen_restart]}",
                        self._callback(
                            "settings.resume_interrupted", _shown(chosen_restart), mutation=True
                        ),
                    ),
                )
            )
        rollover_switch = self.backend.auto_rollover
        chosen_rollover = await _read_value(
            ROLLOVER_TITLE,
            rollover_switch.read if rollover_switch is not None else None,
            lines,
            rollover,
        )
        if chosen_rollover is not None:
            rows.append(
                (
                    Button(
                        f"{mark} {ROLLOVER_TITLE}: {ROLLOVER_LABELS[chosen_rollover]}",
                        self._callback(
                            "settings.auto_rollover", _shown(chosen_rollover), mutation=True
                        ),
                    ),
                )
            )
        return self._group(lines, rows)

    async def _permission_agents(self, notice: str = "") -> RenderedMessage:
        """One row for each agent that takes presets, with the default it starts with, and a line
        for each that takes none."""
        settings = self.backend.permission_presets
        if settings is None:
            return self._message("Launch permissions are unavailable.")
        lines, rows = [f"<b>{PERMISSION_TITLE}</b>", PERMISSION_EFFECT], []
        if notice:
            lines.append(escape(notice))
        for profile_id in settings.profiles:
            title = settings.title(profile_id)
            try:
                label = (
                    f"{title}: {settings.value_label(profile_id, await settings.read(profile_id))}"
                )
            except Exception as error:
                lines.append(f"{escape(title)} could not be read: {escape(str(error))}")
                label = title
            rows.append(
                (Button(label, self._callback("settings.permissions.pick", str(profile_id))),)
            )
        lines += map(escape, settings.unoffered.values())
        return self._group(lines, rows)

    async def model_defaults_page(self, notice: str = "") -> RenderedMessage:
        """One model row and one effort row for each agent that declares a default."""
        settings = self.backend.model_defaults
        if settings is None:
            return self._message("Model and effort are unavailable on this host.")
        lines = [
            f"<b>{escape(MODEL_EFFORT_TITLE)}</b>",
            "Applies to new sessions. A resumed conversation keeps its own model and effort.",
        ]
        if notice:
            lines.append(escape(notice))
        values = {}
        for profile_id in settings.profiles:
            try:
                values[profile_id] = await settings.read(profile_id)
            except Exception as error:
                lines.append(
                    f"{escape(settings.title(profile_id))} could not be read: {escape(str(error))}"
                )
        rows = []
        for profile_id in settings.profiles:
            current = values.get(profile_id)
            if current is None:
                continue
            label = f"{settings.model_row(profile_id)}: {settings.model_word(current.model)}"
            entity = model_entity(str(profile_id), current.model)
            rows.append((Button(label, self._callback("settings.model.edit", entity)),))
        for profile_id in settings.profiles:
            current = values.get(profile_id)
            if current is None:
                continue
            label = f"{settings.effort_row(profile_id)}: {settings.effort_word(current.effort)}"
            entity = model_entity(str(profile_id), current.effort)
            rows.append(
                (
                    Button(
                        label,
                        self._callback("settings.effort.step", entity, mutation=True),
                    ),
                )
            )
        lines += [escape(said) for said in settings.unoffered.values()]
        return self._group(lines, rows)

    async def _model_effort_reply(
        self, entity_id: str, token: str, message_id: int
    ) -> dict[str, object]:
        settings = self.backend.model_defaults
        if settings is None:
            return _reply_arguments(self.root("Model and effort is unavailable."))
        try:
            profile, shown = split_model_entity(entity_id)
            profile_id = ProfileId(profile)
            if profile_id not in settings.profiles:
                return _reply_arguments(self.root("Model and effort is unavailable."))
            current = await settings.read(profile_id)
        except Exception as error:
            screen = await self.model_defaults_page()
            notice = f"Model and effort could not be read: {escape(str(error))}"
            return _reply_arguments(replace(screen, text=f"{notice}\n\n{screen.text}"))
        if not self.callbacks.claim_mutation(
            token, owner_id=self.owner_user_id, chat_id=self.owner_chat_id, message_id=message_id
        ):
            return _reply_arguments(self._message("That action has already run."))
        title = settings.effort_row(profile_id)
        if current.effort != stored_choice(shown):
            screen = await self.model_defaults_page()
            notice = (
                f"{escape(title)} is not what that button showed. Nothing was changed. "
                "Read the row and press again."
            )
            return _reply_arguments(replace(screen, text=f"{notice}\n\n{screen.text}"))
        if not settings.profiles[profile_id].effort_levels:
            notice = (
                f"{escape(title)}: {escape(settings.row(profile_id))} declares no effort "
                "levels to choose here."
            )
            return _reply_arguments(await self.model_defaults_page(notice))
        try:
            intended = settings.next_effort(profile_id, current.effort)
            await settings.set_effort(profile_id, intended, shown=shown)
            landed = await settings.read(profile_id)
        except Exception as error:
            screen = await self.model_defaults_page()
            notice = f"{escape(title)} could not be changed: {escape(str(error))}"
            return _reply_arguments(replace(screen, text=f"{notice}\n\n{screen.text}"))
        return _reply_arguments(
            await self.model_defaults_page(f"{title}: {settings.effort_word(landed.effort)}")
        )

    async def _clear_model_default(
        self, entity_id: str, token: str, message_id: int
    ) -> dict[str, object]:
        settings = self.backend.model_defaults
        if settings is None:
            return _reply_arguments(self.root("Model and effort is unavailable."))
        if not self.callbacks.claim_mutation(
            token, owner_id=self.owner_user_id, chat_id=self.owner_chat_id, message_id=message_id
        ):
            return _reply_arguments(self._message("That action has already run."))
        try:
            profile, shown = split_model_entity(entity_id)
            profile_id = ProfileId(profile)
            if profile_id not in settings.profiles:
                return _reply_arguments(self.root("Model and effort is unavailable."))
            await settings.set_model(profile_id, None, shown=shown)
        except Exception as error:
            return _reply_arguments(
                await self.model_defaults_page(f"Could not clear the model default: {error}")
            )
        return _reply_arguments(
            await self.model_defaults_page(
                f"{settings.model_row(profile_id)}: {settings.model_word(None)}"
            )
        )

    async def _permission_question(self, flow: str, entity_id: str) -> RenderedMessage:
        """The presets of one agent: its default (`settings`), or for one launch (`launch`), where
        the entity is `project|agent`, in the envelope of an earlier pick."""
        settings = self.backend.permission_presets
        if settings is None:
            return self._message("Launch permissions are unavailable.")
        try:
            entity, selected = split_permission_entity(entity_id)
            profile_id = ProfileId(entity.rpartition("|")[2])
            if profile_id not in settings.profiles:
                return self._message("Launch permissions are unavailable for this agent.")
            current = selected or await settings.read(profile_id)
        except Exception as error:
            return self._message(f"Launch permissions could not be read: {escape(str(error))}")
        for_default = flow == "settings"
        offered = settings.choices(profile_id)
        choices = tuple(
            (
                Button(
                    choice.label + (" ✓" if choice.value == current else ""),
                    self._callback(
                        f"{flow}.permissions.set",
                        permission_entity(entity, choice.value),
                        mutation=for_default,
                    ),
                ),
            )
            for choice in offered
        )
        if not for_default:
            choices += (
                (
                    Button(
                        PERMISSION_INHERIT_LABEL,
                        self._callback(f"{flow}.permissions.set", entity),
                    ),
                ),
            )
        lines = [
            PERMISSION_EFFECT
            if for_default
            else "Choose for this session only. The Settings default stays unchanged."
        ]
        lacks = settings.lacks(profile_id)
        if lacks is not None:
            lines.append(escape(lacks))
        text = f"<b>{escape(settings.title(profile_id))}</b>\n" + "\n".join(lines)
        text += "\n\n" + "\n".join(
            f"{escape(choice.label)}: {escape(choice.description)}" for choice in offered
        )
        back = (
            self._callback("settings.permissions.open", "default")
            if for_default
            else self._callback("launch.agents", entity_id)
        )
        return self._message(text, choices, back=back, back_label="Cancel")

    async def _settings_permissions_reply(
        self,
        value: str,
        token: str,
        message_id: int,
    ) -> dict[str, object]:
        settings = self.backend.permission_presets
        if settings is None:
            return _reply_arguments(self._message("Launch permissions are unavailable."))
        try:
            agent, selected = split_permission_entity(value)
            profile_id = ProfileId(agent)
        except ValueError:
            selected = None
        # A button drawn before a choice named its agent carries the bare value, and is refused.
        if selected is None or selected not in settings.profiles.get(profile_id, ()):
            return _reply_arguments(self._message("That permission choice is no longer available."))
        if not self.callbacks.claim_mutation(
            token,
            owner_id=self.owner_user_id,
            chat_id=self.owner_chat_id,
            message_id=message_id,
        ):
            return _reply_arguments(self._message("That action has already run."))
        try:
            await settings.set(profile_id, selected)
        except Exception as error:
            return _reply_arguments(
                self._message(
                    f"Could not save launch permissions: {escape(str(error))}",
                    back=self._callback("settings.open", "default"),
                )
            )
        return _reply_arguments(
            await self._permission_agents(
                f"{settings.title(profile_id)}: {permission_label(selected)}"
            )
        )

    async def _advance[T](
        self,
        token: str,
        message_id: int,
        choice: _ChoicePort[T] | None,
        title: str,
        labels: Mapping[T, str],
        advance: Callable[[T], T],
        draw: Callable[[T], Awaitable[RenderedMessage]],
        *,
        carried: bool = False,
        shown: str | None = None,
        holds_for: str = "",
        by_hand: str = "",
    ) -> dict[str, object]:
        """Claim the press, write, read back and redraw. `carried` is a press whose button
        names its value: it writes that value without reading first, as those rows always did.
        `shown` is what the row said where the press steps on from it: on an old message, where
        the console has stored another value since, the step would be one the owner did not mean,
        so nothing is written and the page is drawn again.
        `holds_for` is said over the page with the value that landed, and `by_hand` with one
        that did not.
        """
        if choice is None:
            return _reply_arguments(self.root(f"{title} is unavailable."))
        if not self.callbacks.claim_mutation(
            token, owner_id=self.owner_user_id, chat_id=self.owner_chat_id, message_id=message_id
        ):
            return _reply_arguments(self._message("That action has already run."))
        # The terminal may have written since the button was drawn. Read before advancing
        # and after writing so that the row shows what the two frontends now share.
        try:
            held = None if carried else await choice.read()
            if shown not in (None, _NAMES_NO_VALUE) and _shown(held) != shown:
                screen = await draw(held)
                notice = (
                    f"{escape(title)} is not what that button showed. Nothing was changed. "
                    "Read the row and press again."
                )
                return _reply_arguments(replace(screen, text=f"{notice}\n\n{screen.text}"))
            intended = advance(held)
            await choice.write(intended)
            landed = await choice.read()
        except Exception:
            return _reply_arguments(self.root(f"{title} could not be changed or verified."))
        screen = await draw(landed)
        if landed == intended and holds_for:
            notice = escape(f"{title} is now {labels.get(landed, str(landed))}. {holds_for}")
            screen = replace(screen, text=f"{notice}\n\n{screen.text}")
        if landed != intended:
            notice = (
                f"{escape(title)} could not be changed; it is still "
                f"<code>{escape(labels.get(landed, str(landed)))}</code>. {escape(by_hand)}"
            ).rstrip()
            screen = replace(screen, text=f"{notice}\n\n{screen.text}")
        return _reply_arguments(screen)

    async def _limits_reply(
        self, action: str, entity_id: str, token: str, message_id: int
    ) -> dict[str, object] | None:
        """Answer a press on a limits row, of this version or an older one. `None` for an action
        no row owns.

        A press writes the value after the one its button showed, and nothing where another value
        has been stored since; no switch asks first (DEC-169). The row is redrawn from what the
        file says after the write, so a refused write shows the unchanged value with a sentence
        saying so.
        """
        account, _, shown = entity_id.partition("|")
        for setting in switched_accounts(self.backend.limit_accounts):
            old = _old_limits_actions(setting)
            if action == _LIMITS_STEP and account == str(setting.account):
                return await self._step_limits(setting, token, message_id, shown)
            if action == old.advance:
                named = None if entity_id == old.entity else entity_id
                return await self._step_limits(setting, token, message_id, named)
            if action == old.ask:
                # The question an older bot drew a button for: the group, whose rows act.
                return _reply_arguments(await self.limits())
            if action == old.set:
                return await self._set_limits(setting, token, message_id, entity_id)
        return None

    async def _step_limits(
        self, setting: LimitAccountSetting, token: str, message_id: int, shown: str | None
    ) -> dict[str, object]:
        spec = setting.spec
        return await self._advance(
            token,
            message_id,
            setting.port,
            spec.title,
            spec.labels,
            lambda value: next_choice(spec.cycle, value),
            lambda value: self.limits({setting.account: value}),
            shown=shown,
        )

    async def _set_limits(
        self, setting: LimitAccountSetting, token: str, message_id: int, value: str
    ) -> dict[str, object]:
        """An older button that names the value to write. One whose value the switch no longer
        has, or holds already, was drawn on a row that has changed since: nothing is written,
        because writing what is held can still move an old file on (`config._writes_of`)."""
        spec = setting.spec
        title = escape(spec.title)
        if value not in spec.labels:
            return await self._limits_unchanged(f"{title} no longer has the value that button set.")
        try:
            held = await setting.port.read()
        except Exception:
            held = None  # and the press below says that it could not be made
        if held == value:
            return await self._limits_unchanged(f"{title} is {escape(spec.labels[value])} already.")
        return await self._advance(
            token,
            message_id,
            setting.port,
            spec.title,
            spec.labels,
            lambda _: value,
            lambda landed: self.limits({setting.account: landed}),
            carried=True,
        )

    async def _limits_unchanged(self, why: str) -> dict[str, object]:
        screen = await self.limits()
        notice = f"{why} Nothing was changed. Read the rows and press again."
        return _reply_arguments(replace(screen, text=f"{notice}\n\n{screen.text}"))

    async def _pairing_reply_for(
        self, action: str, entity_id: str, token: str, message_id: int
    ) -> RenderedMessage:
        if action == "pair.open":
            return await self.pairing_reply()
        if action in _PAIRING_OLD_ASKS:
            return await self.pairing_reply()
        if action in _PAIRING_PRESS_ACTIONS:
            return await self.pairing_action_reply(action, token, message_id, snapshot=entity_id)
        return self._message("That pairing request is no longer available.")

    async def reply_for(
        self, action: str, entity_id: str, token: str, message_id: int
    ) -> dict[str, object]:
        if action.startswith("pair."):
            return _reply_arguments(
                await self._pairing_reply_for(action, entity_id, token, message_id)
            )
        if action == "settings.section":
            groups = {
                SectionKey.REMOTE.value: self.remote,
                SectionKey.MODEL.value: self.model_defaults_page,
                SectionKey.LIMITS.value: self.limits,
                SectionKey.RECOVERY.value: self.recovery,
            }
            group = groups.get(entity_id)
            if group is not None:
                return _reply_arguments(await group())
            return _reply_arguments(self.root("That group is unavailable."))
        if action == "host.remote.open":
            return _reply_arguments(await self.host_reply(entity_id))
        if action == "host.remote":
            # The question an older bot drew a button for. The direction buttons act now
            # (DEC-169), so this one shows the screen that carries them, and changes nothing.
            return _reply_arguments(await self.host_reply(entity_id))
        if action in _HOST_DIRECTION_PRESSES:
            return await self._host_remote_control_act_reply(entity_id, token, message_id)
        if action == "settings.resume_after_limit":
            return await self._advance(
                token,
                message_id,
                self.backend.resume_after_limit,
                RESUME_TITLE,
                RESUME_LABELS,
                not_,
                lambda value: self.recovery(resume=value),
                shown=entity_id,
            )
        if action == "settings.early_reset":
            return await self._advance(
                token,
                message_id,
                self.backend.early_reset_notice,
                EARLY_RESET_TITLE,
                EARLY_RESET_LABELS,
                next_early_reset_notice,
                lambda value: self.limits(early_reset=value),
                shown=entity_id,
            )
        if action == "settings.auto_rollover":
            return await self._advance(
                token,
                message_id,
                self.backend.auto_rollover,
                ROLLOVER_TITLE,
                ROLLOVER_LABELS,
                not_,
                lambda value: self.recovery(rollover=value),
                shown=entity_id,
            )
        if action == "settings.resume_interrupted":
            return await self._advance(
                token,
                message_id,
                self.backend.resume_interrupted,
                RESTART_RESUME_TITLE,
                RESTART_RESUME_LABELS,
                not_,
                lambda value: self.recovery(resume_interrupted=value),
                shown=entity_id,
            )
        if action == "settings.open":
            return _reply_arguments(self.root())
        if action == "settings.permissions.open":
            return _reply_arguments(await self._permission_agents())
        if action == "settings.permissions.pick":
            return _reply_arguments(await self._permission_question("settings", entity_id))
        if action == "settings.permissions.set":
            return await self._settings_permissions_reply(entity_id, token, message_id)
        if action == "settings.effort.step":
            return await self._model_effort_reply(entity_id, token, message_id)
        if action == "settings.model.clear":
            return await self._clear_model_default(entity_id, token, message_id)
        for remote_default in self.backend.remote_control_defaults.values():
            if action == _remote_default_action(remote_default):
                profile_id, spec = remote_default.profile_id, remote_default.spec
                # A button of an older bot names the agent instead of a value.
                named = {state.value: state for state in spec.states}.get(entity_id)
                return await self._advance(
                    token,
                    message_id,
                    remote_default.port,
                    remote_default.title,
                    REMOTE_CONTROL_DEFAULT_LABELS,
                    lambda value: named or next_remote_control_default(value, spec.states),
                    lambda value: self.remote({profile_id: value}),
                    carried=named is not None,
                    holds_for=spec.holds_for,
                    by_hand=remote_control_default_by_hand(spec),
                )
        reply = await self._limits_reply(action, entity_id, token, message_id)
        if reply is not None:
            return reply
        return _reply_arguments(self.root("That action is no longer available."))
