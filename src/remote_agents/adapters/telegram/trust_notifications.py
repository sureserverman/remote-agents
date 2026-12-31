"""The folder-trust question as a standing message, and what it becomes once answered.

**One renderer, two callers.** The launch reply and the notification sent on its own say the same
thing about the same session, and saying it twice would be two wordings to keep in step — so
`_launch_reply` renders through here rather than beside it.

Barless by construction (DEC-032). The navigation bar is appended at one choke point, and a
notification is a message rather than a screen: pressing "Sessions" on a message that outlives
the screen it was sent from is a different act from pressing it on the screen itself. These
call `render_message` directly, which is the mechanism and not an oversight.

**No filesystem path, which is a deliberate departure from the plan's sketch.** That asked for
the folder in `<code>` beneath the headline, and the bot cannot honour it: `CatalogProject`
carries `opaque_id`, `name`, `area` and `group` and no path, and this surface renders host
paths nowhere. The session's display identity is what every other message here names it by,
so it is what this names it by too.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from html import escape

from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError

from remote_agents.adapters.telegram.grammar import notice
from remote_agents.adapters.telegram.labels import AgentIcons, button
from remote_agents.adapters.telegram.notifications import (
    NOTIFIED_DETAIL_ACTION,
    _markup,
    attach_open,
    open_button,
    session_subject,
)
from remote_agents.adapters.telegram.presenters import (
    Button,
    RenderedMessage,
    _validate_callback,
    render_message,
)
from remote_agents.application.notification_policy import REFUSALS_BEFORE_ABANDONING
from remote_agents.application.relative_time import age_short
from remote_agents.application.session_actions import notifiable, state_word
from remote_agents.application.session_views import listed_in_sessions, owner_dialog
from remote_agents.domain.models import SessionId, SessionRecord, SessionState
from remote_agents.domain.trust import answerable
from remote_agents.ports.trust_notifications import (
    StandingTrustQuestion,
    TrustNotificationStore,
)

TRUST_LABEL = "Trust this project"
DECLINE_LABEL = "Don't trust — close it"

_MARK = "\U0001f512"  # 🔒
_HEADLINE = "Waiting to be trusted"

_LOG = logging.getLogger(__name__)

#: What one `_ask` did, so `pass_once` can apply DEC-049's rule over the whole pass.
_REFUSED = "refused"
_DELIVERED = "delivered"


def render_trust_question(
    record: SessionRecord,
    *,
    answerable: bool,
    trust: str | None = None,
    decline: str,
    icons: AgentIcons = AgentIcons(),
    project: str | None = None,
    age: str | None = None,
    open_session: str | None = None,
) -> RenderedMessage:
    """The question, with the answers this project can actually give for that agent.

    `answerable` is the profile half of the policy, decided by the caller rather than here:
    saying *yes* means typing into the agent's own dialog and is confined to the agents whose
    dialog this project reads, while saying *no* ends a session that never started and is
    available for all of them.

    **One answer to a row**, as the redesign draws it: the owner overruled DEC-083's one row on
    2026-12-31. `age`, and `open_session` for its `↗ Open #n`, are the standing notice's; the
    launch reply that is itself the question gives neither.
    """
    if answerable and trust is None:
        raise ValueError("an answerable trust question needs a trust callback")
    subject = session_subject(icons, record, project)
    rows: list[tuple[Button, ...]] = []
    if answerable and trust is not None:
        _validate_callback(trust)
        rows.append((button("session.trust", TRUST_LABEL, trust),))
    _validate_callback(decline)
    rows.append((button("session.decline", DECLINE_LABEL, decline),))
    if open_session is not None:
        _validate_callback(open_session)
        rows.append((open_button(subject.number, open_session),))
    return render_message(
        notice(_MARK, _HEADLINE, subject, "Nothing runs until you answer.", age=age),
        tuple(rows),
    )


def render_trust_settled(
    record: SessionRecord,
    *,
    open_session: str,
    icons: AgentIcons = AgentIcons(),
    project: str | None = None,
) -> RenderedMessage:
    """What the standing question becomes once it has an answer.

    **An amendment carries its keyboard** (DEC-034), so a trusted session's message keeps a way
    into the session it is about rather than becoming a paragraph the owner can do nothing
    with. A declined one carries none, and that is the same rule rather than an exception to
    it: there is no longer a session to open, and a button that answers "no longer available"
    is worse than no button.
    """
    # `listed_in_sessions`, not `state is ENDED`. Which sessions still exist as far as a
    # surface is concerned is one decision with one home (DEC-017), and a frontend answering
    # it inline is the exact shape `test_no_frontend_decides_for_itself_which_sessions_are_
    # listed` exists to catch — it caught this. The question here is that question: is there
    # still a session to open, or did answering *no* take it away.
    subject = session_subject(icons, record, project)
    if not listed_in_sessions(record):
        return render_message(f"\U0001f6ab <b>Closed without trusting</b>\n{subject}")
    _validate_callback(open_session)
    return render_message(
        f"{_settled_headline(record)}\n{subject}",
        ((open_button(subject.number, open_session),),),
    )


class TrustNotifier:
    """Ask each untrusted session's question once, and amend it once it has an answer.

    **The pass is the whole of it, and it is deliberately state-driven rather than
    event-driven.** Nothing tells this object that a session entered `UNTRUSTED`: the launch
    that produced it may have come from the other surface, or from a process that has since
    restarted. So it reads the records, and the durable row is what stops it asking twice —
    which is also what makes it correct across a restart, the case the row exists for.

    Four properties, each answering a way this could be wrong:

    - **One message per session.** A standing row that is not settled means the question is
      already on the owner's phone, whatever this process remembers.
    - **A repeat is amended, not re-sent** (DEC-034, DEC-048). The owner is alerted once; the
      answer changes the message they already have rather than arriving beside it.
    - **Three consecutive refusals abandon it** (DEC-049), with one journal line. A chat that
      will not take the message is not hammered forever, and the drop goes to the journal
      rather than to the chat that just refused — telling the owner there would mean sending a
      message about a message that could not be sent.
    - **Three consecutive raising settles stop settling it** (DEC-049's rule and bound, its own
      count). A deletion or amendment that keeps raising is not retried every pass for as long
      as the record lives; the row stays unsettled, so a restart tries again. A strike counts
      only when something else got through in the same pass, as for the ask.

    Delivery is **send, then mint, then attach the keyboard**, copied from `ActivityNotifier`
    for its reason and not for symmetry: `bind_pending` adopts every unbound token in the chat,
    so a token minted before an awaited send can be claimed by a render that interleaved with
    it. Minting against a message id that already exists closes that window rather than
    narrowing it.
    """

    def __init__(
        self,
        *,
        sessions: object,
        store: TrustNotificationStore,
        view: object,
        callbacks: object,
        owner_user_id: int,
        trust_dialogs: Mapping[str, object] | None = None,
        redraw_sessions: Callable[[object, int, int], Awaitable[bool]] | None = None,
        icons: AgentIcons = AgentIcons(),
        project_name: Callable[[str], str] | None = None,
    ) -> None:
        self._lock = asyncio.Lock()
        self._icons = icons
        #: The catalogue's name for a project: a stored record's slug is its opaque id.
        self._project_name = project_name
        self._redraw_sessions = redraw_sessions
        self._sessions = sessions
        self._store = store
        self._view = view
        # Which profiles carry *both* answers, handed in like every other provider fact this
        # adapter is not allowed to look up (DEC-070). Its own parameter rather than a reach
        # into `view`: the live view is the chat's screen and knows nothing about agents, and
        # an earlier draft that read it from there would have raised `AttributeError` on the
        # first real notification while every unit test passed -- the fake view had grown the
        # attribute the real one never had.
        self._trust_dialogs = dict(trust_dialogs or {})
        self._callbacks = callbacks
        self._owner_user_id = owner_user_id
        self._bot: object | None = None
        #: Consecutive refusals per session. Consecutive, not cumulative: an outage that ends
        #: must not have spent the budget, or a chat that was briefly unreachable months ago
        #: would abandon its next question on the first hiccup.
        self._refusals: dict[str, int] = {}
        #: Sessions already given up on, so the journal line is written once rather than on
        #: every pass for as long as the record survives.
        self._abandoned: set[str] = set()
        #: Consecutive raising settles per session, and the sessions given up on. Their own
        #: count rather than `_refusals`: a streak left over from asking must not shorten the
        #: budget for settling, which is a different message failing for a different reason.
        self._settle_raises: dict[str, int] = {}
        self._settle_abandoned: set[str] = set()
        #: Sessions whose message exists but whose bookkeeping did not finish -- the durable
        #: row, the keyboard, or both. **The owner already has this message**, so the session
        #: must not be sent another; what is owed is the rest of the delivery, and the next
        #: pass finishes it from here rather than starting again.
        #:
        #: Without it the two half-failures are silent and opposite. A `remember` that failed
        #: after a successful send leaves no row, so the next pass reads "never asked" and
        #: sends a *duplicate*. An `attach` that failed after a successful `remember` leaves a
        #: row, so the next pass reads "already asked" and skips -- stranding a question on
        #: the owner's phone with no buttons on it, permanently and with no retry.
        self._incomplete: dict[str, int] = {}
        #: Sessions whose question is already on the owner's screen, because the bot's own
        #: launch reply *is* the question (`service._trust_question`). Without this the pass
        #: finds an UNTRUSTED record with no standing row five seconds later and sends the
        #: same two buttons again, which is the "never sent twice" property failing on the
        #: one path where the owner is definitely looking.
        #:
        #: Process-local and deliberately not the durable row. The row would have to name the
        #: live view's message, and settling later *amends* that message -- which by then is
        #: whatever screen the owner has navigated to. Migration 12's `message_id NOT NULL`
        #: leaves no third option without a schema change.
        #:
        #: **Accepted cost, and an earlier comment here got it wrong.** It claimed losing this
        #: on a restart was harmless "because the screen is gone too". It is not: the live
        #: view's anchor and its callback tokens are both durable, precisely so a restart does
        #: not void the buttons in the chat. So after a restart the launch reply is still
        #: standing, still showing the question and still pressable, and this pass -- having
        #: lost the set and never written a row -- sends a second copy. One extra message in a
        #: narrow window, never silence, which is the direction to fail in.
        self._asked_on_screen: set[str] = set()
        #: Sessions whose question went out while a dialog only the owner may answer was up,
        #: so it carries no answers (BL-146). Kept so a half-delivered one is finished without
        #: its keyboard, rather than given the folder answers on the retry.
        self._unanswerable: set[str] = set()

    def _project(self, record: SessionRecord) -> str | None:
        """The catalogue's name for the record's project, or None to keep the record's own."""
        if self._project_name is None:
            return None
        name = self._project_name(str(record.project_id))
        return None if name == str(record.project_id) else name

    def note_asked_on_screen(self, session_id: object) -> None:
        """The bot rendered the question itself, so this pass must not send it again."""
        self._asked_on_screen.add(str(session_id))

    def attach(self, bot: object) -> None:
        """Hand it the Telegram application, which arrives long after construction."""
        self._bot = bot

    async def question_for_message(
        self, session_value: str, message_id: int
    ) -> StandingTrustQuestion | None:
        """Match a standing trust question or receipt by its durable message and chat."""
        try:
            session_id = SessionId.parse(session_value)
        except ValueError:
            return None
        standing = await self._store.standing_for(session_id)
        if (
            standing
            and standing.chat_id == self._view.chat_id
            and standing.message_id == message_id
        ):
            return standing
        return None

    async def retire_if_finished(self, session_value: str) -> None:
        """Handle a stop from this bot without waiting for the next reconciliation pass."""
        if self._bot is None:
            return
        async with self._lock:
            standing = await self._store.standing_for(SessionId.parse(session_value))
            if standing is None or standing.chat_id != self._view.chat_id:
                return
            for record in await self._sessions.list_sessions():
                if record.session_id == standing.session_id and not notifiable(record.state):
                    await self._retire(standing)
                    break

    async def _release_anchor(self, standing: StandingTrustQuestion) -> bool:
        """Recover a trust-only legacy anchor without overwriting a later menu at the same ID."""
        revision = self._view.revision
        actions = self._callbacks.actions_for_message(standing.chat_id, standing.message_id)
        if not actions:
            # A keyboardless secret or a pending action can occupy this anchor. Wait until
            # a menu publication makes ownership known, or the anchor moves.
            return self._view.remembers_board(standing.message_id)
        if any(
            entity != str(standing.session_id)
            or action not in {"session.trust", "session.decline", "session.detail"}
            for action, entity in actions
        ):
            return True
        if self._redraw_sessions is None:
            return False
        return await self._redraw_sessions(self._bot, standing.message_id, revision)

    async def _retire(self, standing: StandingTrustQuestion) -> None:
        if standing.message_id == self._view.anchor():
            if not await self._release_anchor(standing):
                return
        else:
            self._callbacks.prune_for_message(standing.chat_id, standing.message_id)
            if await self._view.retire_notice(self._bot, standing.message_id) is False:
                return
        await self._store.forget(standing)
        self._incomplete.pop(str(standing.session_id), None)

    async def pass_once(self) -> None:
        async with self._lock:
            await self._pass_once()

    async def _pass_once(self) -> None:
        """Ask what is unasked, amend what has been answered, and leave the rest alone."""
        if self._bot is None:
            return
        records = {
            str(record.session_id): record for record in await self._sessions.list_sessions()
        }
        # **Refusals are collected, not counted, until the pass is over** -- DEC-049's clause
        # that a strike is only recorded when at least one other send *succeeded* in the same
        # pass. When nothing got through, the refusals are evidence about an outage rather
        # than about any session, and counting them abandons every standing question over a
        # Telegram hiccup. At a five-second cadence that is fifteen seconds to permanent
        # silence, which is the failure DEC-049 exists to prevent and is sharper here than it
        # is for the activity pass.
        refused: list[str] = []
        delivered = 0
        for key, record in records.items():
            if record.state is not SessionState.UNTRUSTED:
                continue
            outcome = await self._ask(key, record)
            if outcome is _REFUSED:
                refused.append(key)
            elif outcome is _DELIVERED:
                delivered += 1
        if delivered:
            # A stop on the console can commit while Telegram is accepting the message.
            records = {
                str(record.session_id): record for record in await self._sessions.list_sessions()
            }
            for key in refused:
                self._strike(key)
        elif refused:
            _LOG.info(
                "no folder-trust question got through this pass (%d refused); treating it as "
                "an outage rather than as evidence about any one session",
                len(refused),
            )
        # A session gone from the listing, or back on the question, is not on a streak: the
        # next answer is to a new message. Dropping it here keeps the count consecutive, lets
        # a re-asked question be settled, and prunes what would otherwise grow for good.
        for key in [*self._settle_raises, *self._settle_abandoned]:
            record = records.get(key)
            if record is None or record.state is SessionState.UNTRUSTED:
                self._settle_raises.pop(key, None)
                self._settle_abandoned.discard(key)
        for key, message_id in tuple(self._incomplete.items()):
            record = records.get(key)
            if record is not None and record.state is not SessionState.UNTRUSTED:
                await self._store.remember(
                    record.session_id, chat_id=self._view.chat_id, message_id=message_id
                )
                self._incomplete.pop(key)
        raised: list[str] = []
        settled = 0
        for standing in await self._store.questions(self._view.chat_id):
            key = str(standing.session_id)
            record = records.get(key)
            if record is None or record.state is SessionState.UNTRUSTED:
                # Still asking, or gone from the listing entirely. Neither is an answer, and
                # amending on the second would rewrite a message about a session this service
                # can no longer describe.
                continue
            try:
                if not notifiable(record.state):
                    await self._retire(standing)
                elif not standing.settled and key not in self._settle_abandoned:
                    await self._settle(standing, record)
                else:
                    continue
            except Exception:
                # Per session, not per pass. One chat refusing an amendment must not defer
                # every other session's answer by a whole interval.
                _LOG.exception(
                    "could not settle the folder-trust question for session %s", standing.session_id
                )
                raised.append(key)
            else:
                self._settle_raises.pop(key, None)
                # A later question for this session is asked afresh, with its answers.
                self._unanswerable.discard(key)
                settled += 1
        # The same clause as the ask's: a raise is a strike only when something else got
        # through this pass, so an outage spends nothing (DEC-049).
        if delivered or settled:
            for key in raised:
                self._strike_settle(key)

    def _strike_settle(self, key: str) -> None:
        """Record one raising settle, and stop settling at the bound (DEC-049, BL-054)."""
        self._settle_raises[key] = self._settle_raises.get(key, 0) + 1
        if self._settle_raises[key] >= REFUSALS_BEFORE_ABANDONING:
            self._settle_abandoned.add(key)
            _LOG.warning(
                "giving up on settling the folder-trust question for session %s after %d "
                "raising attempts; its row stays unsettled, so a restart tries again",
                key,
                REFUSALS_BEFORE_ABANDONING,
            )

    def _strike(self, key: str) -> None:
        """Record one refusal against a session, and give up at the bound (DEC-049)."""
        self._refusals[key] = self._refusals.get(key, 0) + 1
        if self._refusals[key] >= REFUSALS_BEFORE_ABANDONING:
            self._abandoned.add(key)
            _LOG.warning(
                "giving up on the folder-trust question for session %s after %d refusals; "
                "it can still be answered from the session's own screen",
                key,
                REFUSALS_BEFORE_ABANDONING,
            )

    async def _ask(self, key: str, record: SessionRecord) -> str | None:
        """Send the question if it is owed, and finish delivering one that was half-sent."""
        if key in self._abandoned or key in self._asked_on_screen:
            return None
        message_id = self._incomplete.get(key)
        if message_id is None:
            standing = await self._store.standing_for(record.session_id)
            if standing is not None:
                if not standing.settled:
                    return
                # A previous question can still carry its amended Open session button.
                if (
                    standing.chat_id == self._view.chat_id
                    and standing.message_id != self._view.anchor()
                ):
                    self._view.queue_retirement(standing.message_id)
                    self._callbacks.prune_for_message(standing.chat_id, standing.message_id)
            # A dialog only the owner may answer, up instead of the folder question (BL-146):
            # the message says so and gets no buttons, because nothing here presses on it --
            # a trust answer or a decline would read no folder question and press nothing.
            waits = await owner_dialog(self._sessions, record)
            try:
                message_id = await self._view.send_apart(
                    self._bot,
                    {
                        "text": _question_text(
                            record, waits, icons=self._icons, project=self._project(record)
                        ),
                        "parse_mode": ParseMode.HTML,
                    },
                )
            except (BadRequest, TelegramError):
                return _REFUSED
            self._refusals.pop(key, None)
            # **From here the owner has the message**, and everything after it is bookkeeping.
            # Recorded before either write so that a failure in one of them cannot be mistaken
            # for "never asked" on the next pass -- which would send a second copy of a
            # question the owner is already looking at.
            self._incomplete[key] = message_id
            if waits is not None:
                self._unanswerable.add(key)
        try:
            await self._store.remember(
                record.session_id, chat_id=self._view.chat_id, message_id=message_id
            )
            if key in self._unanswerable:
                await attach_open(
                    self._bot,
                    self._callbacks,
                    owner_user_id=self._owner_user_id,
                    chat_id=self._view.chat_id,
                    session_id=str(record.session_id),
                    number=record.display.sequence,
                    message_id=message_id,
                )
                self._incomplete.pop(key, None)
                return _DELIVERED
            await self._attach_answers(
                record,
                message_id,
                # **The profile alone, and deliberately no pane read** -- the one gate this
                # surface does not share with the detail screen, which reads a capture every
                # render (`service._awaiting_trust`, DEC-080). A message is sent once and then
                # outlives its own read, so a capture taken here would pin the button to an
                # observation already stale when it was minted. The press is protected where it
                # can actually be protected: `answer_trust` re-reads the pane before sending
                # anything, and reports a refusal as a refusal (BL-053, `TrustAnswer`). The one
                # pane read before the send (`owner_dialog`, BL-146) can only *withhold* the
                # answers, never offer one, and takes no capture for an agent that declares no
                # dialog only the owner may answer.
                answerable=answerable(record.profile_id, self._trust_dialogs),
            )
        except Exception:
            # Left in `_incomplete`, so the next pass finishes it rather than re-sending. The
            # store write is an idempotent upsert and the keyboard amend is an edit to a
            # message that already exists, so repeating either costs nothing.
            _LOG.exception(
                "the folder-trust question for session %s was sent but not fully delivered; "
                "the next pass will finish it",
                key,
            )
            return _DELIVERED
        self._incomplete.pop(key, None)
        return _DELIVERED

    async def _attach_answers(
        self, record: SessionRecord, message_id: int, *, answerable: bool
    ) -> None:
        session_value = str(record.session_id)
        rendered = render_trust_question(
            record,
            answerable=answerable,
            trust=(
                self._callbacks.create(
                    "session.trust",
                    session_value,
                    self._owner_user_id,
                    self._view.chat_id,
                    message_id,
                    mutation=True,
                )
                if answerable
                else None
            ),
            decline=self._callbacks.create(
                "session.decline",
                session_value,
                self._owner_user_id,
                self._view.chat_id,
                message_id,
                mutation=True,
            ),
            open_session=self._callbacks.create(
                NOTIFIED_DETAIL_ACTION,
                session_value,
                self._owner_user_id,
                self._view.chat_id,
                message_id,
            ),
            icons=self._icons,
            project=self._project(record),
            age=age_short(record.created_at),
        )
        await self._view.amend_apart(
            self._bot,
            message_id,
            {
                "text": rendered.text,
                "parse_mode": ParseMode.HTML,
                "reply_markup": _markup(rendered.keyboard),
            },
        )

    async def _settle(self, standing: StandingTrustQuestion, record: SessionRecord) -> None:
        """Take the answered question out of the chat, and settle its row either way.

        **The question disappears once answered** (DEC-082). It used to be amended in place to
        *Trusted. The agent is running.* with a way into the session, which is what DEC-034 asks
        of an amendment — and the result was a message that had served its purpose and then
        stayed in the chat for good. The owner asked for it to go; the sessions list is already
        the record of what exists, so neither ending needs a standing message to carry it.

        **Amending is the fallback, not the behaviour**, and it is why `render_trust_settled`
        is still here. `discard` answers whether the message is actually gone, and Telegram
        refuses to delete past 48 hours — a question answered days late cannot be removed. The
        wrong response to that is to settle the row and walk away, which leaves the owner a
        message still headed *Waiting to be trusted* with two live answers on it. So a refused
        deletion falls back to the amendment: the message stops asking, even though it stays.

        The row settles on both paths. It records that this question has been dealt with, which
        is true whether the message went or was rewritten — and leaving it unsettled would have
        the next pass try the whole thing again every five seconds.
        """
        if standing.message_id == self._view.anchor():
            if await self._release_anchor(standing):
                await self._store.forget(standing)
            return
        self._callbacks.prune_for_message(standing.chat_id, standing.message_id)
        if await self._view.discard(self._bot, standing.message_id):
            await self._store.settle(record.session_id)
            return
        # **Named as the likely cause, not the verified one.** `discard` answers `False` for
        # any `BadRequest` it does not recognise, so this branch is not proof of the 48-hour
        # window -- that is simply the only cause anyone has seen in a single-owner chat.
        # `LiveView._delete` logs the raw error for the case where it is something else.
        _LOG.info(
            "the folder-trust question for session %s could not be deleted, most likely past "
            "Telegram's 48-hour delete window; amending it in place instead so it stops asking",
            record.session_id,
        )
        rendered = render_trust_settled(
            record,
            icons=self._icons,
            project=self._project(record),
            open_session=self._callbacks.create(
                "session.detail",
                str(record.session_id),
                self._owner_user_id,
                self._view.chat_id,
                standing.message_id,
            ),
        )
        amended = await self._view.amend_apart(
            self._bot,
            standing.message_id,
            {
                "text": rendered.text,
                "parse_mode": ParseMode.HTML,
                "reply_markup": _markup(rendered.keyboard),
            },
        )
        if amended:
            await self._store.settle(record.session_id)
        else:
            await self._retire(standing)


def _settled_headline(record: SessionRecord) -> str:
    """What the amendment says happened, taken from the lifecycle rather than invented here.

    A session can leave `UNTRUSTED` for more than two destinations: the owner trusts it and it
    runs, or declines and it ends -- but its pane can also die, leaving FAILED or PRESERVED,
    or reconciliation can find it ambiguous and orphan it. Branching on "still listed" alone
    called every one of those "Trusted. The agent is running.", which asserts a fact the
    record does not carry.

    `state_word` is the single authority on what a state is called (DEC-029), so the
    non-running endings borrow it rather than growing a second vocabulary here.
    """
    if record.state is SessionState.RUNNING:
        return "✅ <b>Trusted</b>"
    return (
        "🔓 <b>No longer waiting to be trusted</b> "
        f"<code>{escape(state_word(record.state, record.orphan_provenance))}</code>"
    )


def _question_text(
    record: SessionRecord,
    waits: str | None = None,
    *,
    icons: AgentIcons = AgentIcons(),
    project: str | None = None,
) -> str:
    """The question's words alone, for the send that precedes the keyboard.

    With `waits` (a dialog only the owner may answer is up, BL-146) the agent is not asking
    about the folder, so the message says what it waits on instead, and carries no answers.
    """
    age = age_short(record.created_at)
    if waits is not None:
        subject = session_subject(icons, record, project)
        return notice(_MARK, _HEADLINE, subject, escape(waits), age=age)
    return render_trust_question(
        record,
        answerable=False,
        decline="c1_" + "0" * 20,
        icons=icons,
        project=project,
        age=age,
    ).text
