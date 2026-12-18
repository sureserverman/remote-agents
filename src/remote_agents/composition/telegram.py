"""Compose the Telegram service boundary over the shared backend."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from remote_agents.adapters.agents.registry import (
    profile_composers,
    profile_glyphs,
    profile_names,
    profile_trust_dialogs,
)
from remote_agents.adapters.sqlite.callback_state_store import SQLiteCallbackStateStore
from remote_agents.adapters.sqlite.chat_view_store import SQLiteChatViewStore
from remote_agents.adapters.sqlite.expiring_notices import SQLiteExpiringNoticeStore
from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
from remote_agents.adapters.sqlite.standing_notification_store import (
    SQLiteStandingNotificationStore,
)
from remote_agents.adapters.sqlite.trust_notifications import SQLiteTrustNotificationStore
from remote_agents.adapters.telegram import FRONTEND
from remote_agents.adapters.telegram.channel import TelegramChannel
from remote_agents.adapters.telegram.service import (
    PrivateBotBoundary,
    build_private_bot,
    run_private_bot,
)
from remote_agents.application.rollover import rollover_notice_settled
from remote_agents.composition.backend import (
    require_frontend_capabilities,
)
from remote_agents.composition.service import EngineParts, ServiceComposition, compose_service
from remote_agents.config import (
    TelegramSecrets,
)
from remote_agents.ports.agent_usage import AgentLimits
from remote_agents.production import ProductionPaths


async def _no_limits() -> tuple[AgentLimits, ...]:
    """The limits read of a backend that has none: every stop lifts on its schedule alone."""
    return ()


def telegram_channel(
    secrets: TelegramSecrets,
    *,
    runner: Callable[[TelegramSecrets, PrivateBotBoundary], Awaitable[None]] = run_private_bot,
) -> Callable[[EngineParts], TelegramChannel]:
    """The builder that wires the owner's Telegram chat into `serve` as a channel (ARCH-08).

    It composes nothing the engine already has: the `Backend`, the session store, the relay and
    the descriptors all come off `EngineParts`. What it adds is the bot's own state, in the UI
    store, and the check that this host wired what the bot claims to need.
    """

    def build(parts: EngineParts) -> TelegramChannel:
        backend = require_frontend_capabilities(FRONTEND, parts.backend)
        boundary = build_private_bot(
            secrets.owner_user_id,
            secrets.owner_chat_id,
            # The durable store, not the in-memory default: a restart used to void every
            # button in the chat, and only this half of the pair actually fixes that.
            callbacks=SQLiteCallbackStateStore(parts.ui_connection),
            # And the durable anchor for the same reason: a restart that forgot which
            # message the live view is would send a second one and leave the first above it,
            # still holding buttons that — since Stage 1 — still resolve.
            anchors=SQLiteChatViewStore(parts.ui_connection),
            # And the durable standing notifications, which close the other half of that
            # same defect. A restart that forgot which message a session's notification is
            # sent a *second* one on the session's next report and left the first above the
            # live view — observed in the chat on 2026-08-20, when the 21:23 restart turned
            # one session's alert into one message above the menu and one below.
            standing=SQLiteStandingNotificationStore(parts.ui_connection),
            # The whole backend, not five of its fields taken out and handed over one at a
            # time. `catalogue` and `max_label_length` came through here too and are on it;
            # the boundary seeds its render copy of the first from `Backend.catalogue`.
            backend=backend,
            # Profiles come off the backend like everything else now. They were a separate
            # argument for as long as `Backend.profiles` held the domain type and this
            # surface needed its own narrowing; `compose_backend` does that narrowing once,
            # so the line that used to be the plausible-looking mistake is the correct one.
            profiles=backend.profiles,
            # Each curated profile's mark, folded here rather than looked up at render time.
            # The registry is the one module that may import every vertical (ARCH-02/ARCH-04),
            # and the bot is one that may import none, so the mapping is built on this side of
            # that line and handed over — the same shape `usage_readers` is folded in with.
            glyphs=profile_glyphs(parts.descriptors),
            # Each curated profile's name, folded and handed over for the same reason as the
            # marks: the verticals declare it and this surface imports none of them (BL-101).
            names=profile_names(parts.descriptors),
            # The other provider fact this surface is handed rather than knowing: which
            # profiles it may offer *both* answers to. Read off the same registry as the
            # marks, and the same mapping the terminal is given, so the button and the
            # keypress cannot disagree about who can be answered.
            trust_dialogs=profile_trust_dialogs(parts.descriptors),
            project_page_size=parts.config.project_page_size,
            # The durable home for the one standing trust question per session (migration 12).
            # Its absence is what a boundary without a trust pass looks like, so supplying it is
            # the whole of the wiring here.
            trust_store=SQLiteTrustNotificationStore(parts.ui_connection),
            # The early-reset and failed-rollover messages that delete themselves, remembered in
            # the UI store so a restart cannot strand one in the chat.
            notice_store=SQLiteExpiringNoticeStore(parts.ui_connection),
            # When a failed rollover's message is over before its hour: the rule is the pass's.
            rollover_settled=rollover_notice_settled(
                SQLiteRolloverStore(parts.connection), parts.store.get
            ),
            # The prompt relay (DEC-099): its queue lives in the UI store (DEC-090), it types only
            # through the terminal both surfaces share, and it queues only for agents whose
            # "finished" event this service drains -- all read off the one descriptor set.
            message_relay=parts.relay,
            relayable=frozenset(profile_composers(parts.descriptors)),
        )
        return TelegramChannel(boundary, secrets, runner=runner)

    return build


def _private_boundary(
    config,
    connection,
    paths: ProductionPaths,
    secrets: TelegramSecrets,
    *,
    ui_connection,
    runner: Callable[[TelegramSecrets, PrivateBotBoundary], Awaitable[None]] = run_private_bot,
) -> ServiceComposition:
    """`serve` with the owner's Telegram chat as its one channel."""
    return compose_service(
        config,
        connection,
        paths,
        ui_connection=ui_connection,
        channels=(telegram_channel(secrets, runner=runner),),
    )
