"""The bot's half of the host-level Remote Control: what it lists, reads, and warns of.

Sibling of `test_remote_control_actions.py`, which covers the *pane* toggle, and deliberately
not an extension of it: the two share a vocabulary and nothing else. A pane toggle names a
session; this one names the machine, so every assertion here is about a screen that carries no
session id at all.

What is pinned:

* the `/remote` menu entry exists only where the capability is wired, and takes its wording
  from `application` rather than from a literal spelled here (DEC-007);
* the reading is rendered before any direction is offered, and each of the six connections the
  daemon can report renders as a different sentence -- `UNREACHABLE` most of all, because
  reading it as `ERRORED` told an owner the daemon had spoken when nothing had;
* the direction acts on one press (DEC-169, OD-19), what it costs is on the screen above the
  button before the press, the button's token is the idempotency key, a fresh one is minted
  per press, and a replay of one is refused before it reaches the host (DEC-011).
"""

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from backends import (
    CODEX_HOST,
    FakeHostRemoteControl,
    SessionUseCaseDouble,
    backend_for,
    codex_host,
)
from fake_telegram import FakeChat, Sent

from remote_agents.adapters.telegram.grammar import STALE
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import (
    _OWNER_COMMANDS,
    PrivateBotBoundary,
    build_private_bot,
    owner_commands,
    unmarked,
)
from remote_agents.application.host_remote_control import (
    HOST_REMOTE_CONTROL_LABELS,
)
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.domain.models import (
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
from remote_agents.ports.agent_usage import AgentLimits, UsageWindow

OWNER = 7
CHAT = 11
ON = HOST_REMOTE_CONTROL_LABELS[RemoteControlState.ACTIVE]
OFF = HOST_REMOTE_CONTROL_LABELS[RemoteControlState.INACTIVE]


def _bot(control: object | None, **backend: object) -> PrivateBotBoundary:
    return build_private_bot(
        OWNER, CHAT, backend=backend_for(host_remote_controls=codex_host(control), **backend)
    )


def _labels(screen) -> list[str]:
    return [unmarked(unpadded(button.text)) for row in screen.keyboard for button in row]


def _token(screen, label: str) -> str:
    for row in screen.keyboard:
        for button in row:
            if unmarked(unpadded(button.text)) == label:
                return button.callback_data
    raise AssertionError(f"no {label!r} button on {_labels(screen)}")


async def _press(
    bot: PrivateBotBoundary, direction: RemoteControlState
) -> tuple[dict[str, object], str]:
    """One whole owner press: read the screen and press the direction. Returns the reply and
    the token pressed. One press acts (DEC-169), so there is no second half to drive."""
    screen = await bot.settings.host_reply()
    token = _token(screen, HOST_REMOTE_CONTROL_LABELS[direction])
    bot.callbacks.bind_pending(CHAT, 1)
    state = bot.callbacks.resolve(token, owner_id=OWNER, chat_id=CHAT, message_id=1)
    assert state is not None and state.action == "host.remote.set"
    reply = await bot.settings._host_remote_control_act_reply(state.entity_id, token, 1)
    return reply, token


async def _act(bot: PrivateBotBoundary, direction: RemoteControlState) -> dict[str, object]:
    return (await _press(bot, direction))[0]


async def test_the_menu_lists_the_host_toggle_only_where_it_is_wired() -> None:
    """A command menu is set once for the chat, so it must name what this host can do.

    `/resume` is listed unconditionally and answers "unavailable" on a host without it; this
    one is not, because a host with no `codex` has no relay to enrol with at all, and a menu
    entry whose only possible answer is "no" is a worse answer than no entry.
    """
    wired = owner_commands(backend_for(host_remote_controls=codex_host(FakeHostRemoteControl())))
    bare = owner_commands(backend_for())

    assert [command.command for command in bare] == [command.command for command in _OWNER_COMMANDS]
    assert [command.command for command in wired] == [
        command.command for command in _OWNER_COMMANDS
    ] + ["remote"]
    assert wired[-1].description == CODEX_HOST.title


async def test_the_screen_reads_the_daemon_and_offers_the_one_open_direction() -> None:
    control = FakeHostRemoteControl(HostConnection.DISABLED)

    screen = await _bot(control).settings.host_reply()

    assert ON in _labels(screen), _labels(screen)
    assert OFF not in _labels(screen), "a host already off is not offered off again"
    assert "off" in screen.text
    assert "Paisleys-Blender" in screen.text, "the daemon's name for this machine"
    assert control.calls == ["status"], "reading is a read: nothing is claimed and nothing acts"


async def test_the_screen_shows_how_old_a_cached_reading_is_and_its_note() -> None:
    control = FakeHostRemoteControl(HostConnection.CONNECTED)
    note = "A temporary pane was opened and closed for it."

    async def status():
        control.calls.append("status")
        reading = HostRemoteControlStatus.observed(
            control.connection, server_name=control.server_name
        )
        return replace(reading, age_seconds=125.5, note=note)

    control.status = status  # type: ignore[method-assign]

    screen = await _bot(control).settings.host_reply()

    assert "read 2m ago" in screen.text, screen.text
    assert note in screen.text, screen.text


async def test_the_daemons_name_for_this_machine_passes_the_boundary_encoder() -> None:
    """DEC-014: `server_name` is provider text this project never decoded.

    It arrives from `codex`, not from anything here, and this surface sends HTML -- so a name
    carrying markup must reach the message encoded, exactly as a project name or a captured
    line does.
    """
    control = FakeHostRemoteControl(HostConnection.CONNECTED)
    control.server_name = "<b>Paisley</b> & sons"

    screen = await _bot(control).settings.host_reply()

    assert "&lt;b&gt;Paisley&lt;/b&gt; &amp; sons" in screen.text, screen.text
    assert "<b>Paisley</b>" not in screen.text


@pytest.mark.parametrize(
    ("connection", "offered"),
    [
        (HostConnection.DISABLED, (RemoteControlState.ACTIVE,)),
        (HostConnection.CONNECTED, (RemoteControlState.INACTIVE,)),
        (HostConnection.ERRORED, (RemoteControlState.ACTIVE, RemoteControlState.INACTIVE)),
    ],
    ids=lambda value: getattr(value, "value", None),
)
async def test_the_screen_says_what_each_offered_direction_costs_before_the_press(
    connection, offered
) -> None:
    """No question follows the press (DEC-169), so the warning is on the screen that offers
    it: the daemon restarts and running Codex sessions lose their conversation."""
    control = FakeHostRemoteControl(connection)

    screen = await _bot(control).settings.host_reply()

    for direction in offered:
        assert unmarked(CODEX_HOST.cautions[direction]) in unmarked(
            screen.text.replace("&#x27;", "'")
        ), screen.text
    assert "daemon restarts" in screen.text
    assert control.calls == ["status"], "drawing the screen is a read"


async def test_one_press_enrols_the_machine_and_redraws_the_new_reading() -> None:
    control = FakeHostRemoteControl(HostConnection.DISABLED)

    result = await _act(_bot(control), RemoteControlState.ACTIVE)

    assert control.calls[:2] == ["status", "set_state:active"]
    assert control.connection is HostConnection.CONNECTED
    assert "on" in result["text"]
    assert OFF in [
        unmarked(unpadded(button.text))
        for row in result["reply_markup"].inline_keyboard
        for button in row
    ], "the screen comes back offering the direction that is now the open one"


async def test_every_press_mints_its_own_idempotency_key() -> None:
    """A failed toggle burns its key, so a reused one would make the retry impossible.

    Driven as two whole presses in opposite directions, because that is the shape in which a
    shared key actually bites: the fake refuses a repeat exactly as the service does, so a
    constant key fails the second press rather than merely looking wrong.
    """
    control = FakeHostRemoteControl(HostConnection.DISABLED)
    bot = _bot(control)

    await _act(bot, RemoteControlState.ACTIVE)
    await _act(bot, RemoteControlState.INACTIVE)

    assert control.calls == [
        "status",
        "set_state:active",
        "status",
        "status",
        "set_state:inactive",
        "status",
    ]
    assert len(control.claimed) == 2, "two presses, two keys"
    assert control.connection is HostConnection.DISABLED


async def test_the_key_is_the_token_the_owner_actually_pressed() -> None:
    """Where the key comes from, stated once: the mutation token of that exact press."""
    control = FakeHostRemoteControl(HostConnection.DISABLED)

    _, token = await _press(_bot(control), RemoteControlState.ACTIVE)

    assert control.claimed == {token}


async def test_a_replayed_press_never_reaches_the_host() -> None:
    """DEC-011: the token is claimed once, and the second delivery says so instead of acting."""
    control = FakeHostRemoteControl(HostConnection.DISABLED)
    bot = _bot(control)
    _, token = await _press(bot, RemoteControlState.ACTIVE)
    acted = list(control.calls)

    replay = await bot.settings._host_remote_control_act_reply("active", token, 1)

    assert replay["text"].startswith(STALE)
    assert control.calls == [*acted, "status"], "the redelivery only read: it set nothing"


async def test_an_older_direction_button_shows_the_screen_and_changes_nothing() -> None:
    """A `/remote` message an older bot sent carries `host.remote`, which opened a question.
    No question exists now, so that button redraws the host screen, whose buttons act."""
    control = FakeHostRemoteControl(HostConnection.DISABLED)
    bot = _bot(control)
    token = bot.settings._callback("host.remote", "active")
    bot.callbacks.bind_pending(CHAT, 1)

    reply = await bot._reply_for("host.remote", "active", token=token, message_id=1)

    assert control.calls == ["status"], control.calls
    assert ON in [
        unmarked(unpadded(button.text))
        for row in reply["reply_markup"].inline_keyboard
        for button in row
    ]


async def test_a_machine_that_never_answered_does_not_read_as_a_daemon_that_did() -> None:
    """`UNREACHABLE` and `ERRORED` are different facts and must not be one sentence.

    `ERRORED` is the daemon speaking about its own broken connection; `UNREACHABLE` is this
    project failing to reach `codex` at all -- on a host where it is not installed, every
    path fails that way. Conflating them left an owner pressing a button that could never
    explain itself, so the wording has to name the missing program.
    """
    errored = await _bot(FakeHostRemoteControl(HostConnection.ERRORED)).settings.host_reply()
    unreachable = await _bot(
        FakeHostRemoteControl(HostConnection.UNREACHABLE)
    ).settings.host_reply()

    assert errored.text != unreachable.text
    assert "broken" in errored.text and "broken" not in unreachable.text
    assert "installed" in unreachable.text and "installed" not in errored.text


def _reading(screen) -> str:
    """The line under the title: the reading alone, without the sentence explaining it.

    Compared rather than the whole screen, and the difference is not cosmetic -- the sentences
    were already distinct while two *readings* said the same word, which is the half an owner
    scans. Asserting on the whole text let exactly that through.
    """
    return screen.text.splitlines()[1]


async def test_each_connection_the_daemon_can_report_reads_as_its_own_word() -> None:
    """Six members, six readings -- and `DAEMON_ABSENT` must not read as `DISABLED` either.

    The domain says why in its own words: a host whose flag is on but whose daemon is down is
    one daemon start away from reachable, so "off" is the direction of wrongness an owner acts
    on by not acting.
    """
    readings = {
        connection: _reading(await _bot(FakeHostRemoteControl(connection)).settings.host_reply())
        for connection in HostConnection
    }

    assert len(set(readings.values())) == len(HostConnection), readings


async def test_a_host_that_wired_no_toggle_says_so_at_every_door() -> None:
    bot = _bot(None)

    screen = await bot.settings.host_reply()
    acted = await bot.settings._host_remote_control_act_reply("active", "token", 1)

    for text in (screen.text, acted["text"]):
        assert text == "Remote Control is unavailable on this machine."
    assert ON not in _labels(screen), "nothing to press on a host that cannot do it"


class _NoSessions(SessionUseCaseDouble):
    """A host with nothing running, which is exactly when the account blocks matter most."""

    async def list_sessions(self) -> list[object]:
        return []

    async def refresh_readiness(self) -> None:
        return None


class _OneSession(_NoSessions):
    """The other branch of the list, which renders its rows through a different string."""

    async def list_sessions(self) -> list[SessionRecord]:
        return [
            SessionRecord(
                session_id=SessionId.parse("11111111-1111-4111-8111-111111111111"),
                project_id=ProjectId("opaque-editor"),
                profile_id=ProfileId("claude"),
                display=SessionDisplayIdentity("Demo", "Claude", "regular", 1),
                state=SessionState.RUNNING,
                created_at=datetime(2026, 8, 27, 6, 0, tzinfo=UTC),
            )
        ]


async def _one_limit() -> tuple[AgentLimits, ...]:
    return (AgentLimits(ProfileId("codex"), (UsageWindow("week", 61.0),)),)


@pytest.mark.parametrize("sessions", [_NoSessions, _OneSession], ids=["empty", "one row"])
async def test_the_sessions_list_leaves_this_machine_to_its_own_settings_page(sessions) -> None:
    """A fact about the account belongs on the screen about every session, under the block
    that is already about the account rather than about any row.

    Both branches, because they are two different strings a stage away from disagreeing: a
    list with rows and a list with none are assembled separately, and the empty one is exactly
    where an owner who has just stopped their last session is standing.
    """
    bot = build_private_bot(
        OWNER,
        CHAT,
        backend=backend_for(
            sessions=sessions(),
            catalogue=(CatalogProject("opaque-editor", "Demo", "/dev/demo", 0),),
            limits=_one_limit,
            host_remote_controls=codex_host(FakeHostRemoteControl(HostConnection.CONNECTED)),
        ),
        profiles=(ProfileAvailability("claude", True, None),),
    )

    text = (await bot.sessions._sessions_reply()).text
    page = (await bot.settings.host_reply()).text

    assert "Limits" in text and CODEX_HOST.title not in text
    assert CODEX_HOST.title in page and "Paisleys-Blender" in page


async def test_a_host_with_no_toggle_leaves_the_sessions_list_as_it_was() -> None:
    bot = build_private_bot(
        OWNER, CHAT, backend=backend_for(sessions=_NoSessions(), limits=_one_limit)
    )

    text = (await bot.sessions._sessions_reply()).text

    assert CODEX_HOST.title not in text
    assert "Limits" in text


# --- Pairing ---------------------------------------------------------------------------


async def _remote_screen(bot: PrivateBotBoundary) -> FakeChat:
    """A chat already showing `/remote`, which is where the Pair button is drawn."""
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    await bot.remote_command(chat.message_update("/remote"), None)
    return chat


async def _pair_token(bot: PrivateBotBoundary, chat: FakeChat) -> str:
    """Draw the remote screen into `chat` and return the token its Pair button carries."""
    if not chat.content_messages:
        await bot.remote_command(chat.message_update("/remote"), None)
    anchor = chat.messages[chat.content_messages[0].message_id]
    return next(
        button.callback_data
        for row in anchor.reply_markup.inline_keyboard
        for button in row
        if unmarked(unpadded(button.text)) == "Pair a phone"
    )


async def _pair(bot: PrivateBotBoundary) -> Sent:
    """One whole owner press of Pair, driven through `callback` like a real thumb.

    **This used to call `bot._host_pair_reply(token, 1)` directly, and that is why the
    feature shipped broken.** Calling the reply builder proves what the message would say; it
    proves nothing about how the message is *delivered*, and delivery was the defect: the
    arguments carried `protect_content`, the live view sent them to `editMessageText`, and
    the real bot raises `TypeError` for that argument. Every assertion below passed while no
    owner could ever receive a code.

    So the press now goes through `PrivateBotBoundary.callback` against `FakeChat`, whose bot
    validates arguments against the real `telegram.Bot` signatures. What comes back is the
    outbound call the owner would actually have received.
    """
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    await bot.remote_command(chat.message_update("/remote"), None)
    anchor = chat.messages[chat.content_messages[0].message_id]
    token = next(
        button.callback_data
        for row in anchor.reply_markup.inline_keyboard
        for button in row
        if unmarked(unpadded(button.text)) == "Pair a phone"
    )
    before = {message.message_id for message in chat.content_messages}
    await bot.callback(chat.press(token), None)

    # The code is sent apart from the live view, so it is the NEW message -- not the anchor,
    # which the same press redraws with the ordinary host screen.
    fresh = [message for message in chat.content_messages if message.message_id not in before]
    assert len(fresh) == 1, f"expected exactly one new message, got {len(fresh)}"
    return fresh[0]


@pytest.mark.parametrize(
    "connection",
    [HostConnection.CONNECTED, HostConnection.CONNECTING],
    ids=lambda c: c.value,
)
async def test_pairing_is_offered_where_there_is_a_link_to_pair_to(connection) -> None:
    bot = _bot(FakeHostRemoteControl(connection))
    assert "Pair a phone" in _labels(await bot.settings.host_reply())


@pytest.mark.parametrize(
    "connection",
    [
        HostConnection.DISABLED,
        HostConnection.DAEMON_ABSENT,
        HostConnection.ERRORED,
        HostConnection.UNREACHABLE,
    ],
    ids=lambda c: c.value,
)
async def test_pairing_is_not_offered_where_a_code_would_expire_unused(connection) -> None:
    """An action that was never available must not render as one that is broken."""
    bot = _bot(FakeHostRemoteControl(connection))
    assert "Pair a phone" not in _labels(await bot.settings.host_reply())


async def test_the_code_is_sent_once_with_no_keyboard_under_it() -> None:
    """A button here would be a control that re-renders a message that IS a secret."""
    control = FakeHostRemoteControl(HostConnection.CONNECTED)
    reply = await _pair(_bot(control))

    text = reply.text
    assert "ZZZZ-9999" in text
    # No *buttons*, which is the property that matters: an empty markup renders nothing, and
    # what must not be there is a control that could re-send the message. Every other screen
    # in this bot ends in the navigation bar; this one deliberately does not.
    # **One button, and what it is matters more than that there is one.** The rule this
    # message lives under is "no control that can RE-SEND the secret", which until
    # 2026-09-04 was implemented as "no keyboard at all". A `copy_text` button is handled
    # entirely by the client: pressing it copies and sends nothing to the bot, so there is
    # no callback, no re-render, and nothing that could produce a second copy in the chat.
    # A callback button here would still be forbidden, and that is what this asserts.
    buttons = [button for row in reply.reply_markup.inline_keyboard for button in row]
    assert len(buttons) == 1, f"expected exactly one button, got {buttons}"
    assert buttons[0].copy_text is not None, "the button must be a client-side copy"
    assert buttons[0].copy_text.text == "ZZZZ-9999", "it must copy the code, not something else"
    assert buttons[0].callback_data is None, (
        "a callback under a secret is a control that can re-send it"
    )
    # Unforwardable and unsavable in the client, like a captured pane and for a stronger
    # reason: a pane carries what an agent printed, this carries a key to the machine. This
    # is the assertion the old direct-call test could not really make: it read the argument
    # off a dict nobody had sent, and the real bot rejects that argument on the path the
    # code was actually taking.
    assert reply.protect_content is True
    # The four things the message has to teach, asserted as properties rather than as the
    # sentences that carry them -- the wording was rewritten once already and the test that
    # pinned its old words would have failed for a message that got *better*.
    assert "control of this machine" in text, "the holder's power is not stated"
    assert "Valid for about" in text, "no deadline the owner can act on"
    assert "turn" in text and "off to end it" in text, "no way to end a pairing is named"
    assert "removes itself" in text, "the owner is not told what happens to the message"
    assert "every device signed into this account" in text, (
        "the medium keeps it until then and the message must say so"
    )
    assert control.calls.count("pair") == 1


async def test_the_pairing_token_is_the_idempotency_key() -> None:
    control = FakeHostRemoteControl(HostConnection.CONNECTED)
    bot = _bot(control)
    chat = await _remote_screen(bot)
    token = await _pair_token(bot, chat)

    await bot.callback(chat.press(token), None)

    assert control.claimed == {token}


async def test_a_replayed_pair_press_mints_no_second_code() -> None:
    """Two codes from one press is two live secrets, and only one is on the owner's screen."""
    control = FakeHostRemoteControl(HostConnection.CONNECTED)
    bot = _bot(control)
    chat = await _remote_screen(bot)
    token = await _pair_token(bot, chat)
    anchor = chat.content_messages[0].message_id

    await bot.callback(chat.press(token), None)
    sent_after_first = len(chat.content_messages)
    await bot.callback(chat.press(token, on=anchor), None)

    # The property that matters, and the only one worth pinning: one press, one code. The
    # *wording* the second press gets is deliberately not asserted -- driven through the real
    # `callback`, a spent token is refused by the callback registry before the pairing path
    # runs at all, so the screen says "no longer available" rather than "already run". The
    # old direct-call test asserted the latter because it bypassed the registry entirely.
    assert control.calls.count("pair") == 1
    assert len(chat.content_messages) == sent_after_first, "a replay must not send a second code"


async def test_a_failed_mint_says_so_without_repeating_what_the_provider_printed() -> None:
    control = FakeHostRemoteControl(HostConnection.CONNECTED)
    control.fail_with = RuntimeError("relay refused code ZZZZ-9999 at /home/user/.codex")
    bot = _bot(control)
    chat = await _remote_screen(bot)
    anchor = chat.content_messages[0].message_id

    await bot.callback(chat.press(await _pair_token(bot, chat)), None)

    text = chat.messages[anchor].text
    assert "ZZZZ-9999" not in text
    assert ".codex" not in text
    # And it does not claim nothing happened: a mint can fail after the relay produced a live
    # code this process never rendered and cannot revoke.
    assert "expires on its own" in text
    assert "setting changed" in text
    assert len(chat.content_messages) == 1, "a failed mint must not send a message of its own"


async def test_pairing_on_a_host_with_no_toggle_says_it_is_unavailable() -> None:
    """The capability is gone between the screen being drawn and the button being pressed."""
    control = FakeHostRemoteControl(HostConnection.CONNECTED)
    bot = _bot(control)
    chat = await _remote_screen(bot)
    token = await _pair_token(bot, chat)
    anchor = chat.content_messages[0].message_id
    bot.backend = replace(bot.backend, host_remote_controls=codex_host(None))

    await bot.callback(chat.press(token), None)

    assert "unavailable" in chat.messages[anchor].text.casefold()
    assert len(chat.content_messages) == 1, "nothing was sent apart"


async def test_the_deadline_is_a_duration_and_survives_being_run_tomorrow() -> None:
    """A deadline the owner acts on, and a fixture that does not rot.

    Both halves were learned the same way. The message gives minutes remaining rather than a
    bare clock time because a pairing code lives minutes and "expires at 13:00:00 BST" makes a
    reader do arithmetic; and the fake's expiry is relative because the first version pinned
    an instant that was in the future when it was written and in the past when the plan's full
    clean pass ran an hour later.
    """
    control = FakeHostRemoteControl(HostConnection.CONNECTED)
    control.expires_in_minutes = 5
    reply = await _pair(_bot(control))

    # The form, not the arithmetic. The count floors rather than rounds, deliberately -- a
    # deadline that overstates the time left is the one direction that costs the owner
    # something -- so pinning an exact number here would be pinning the rounding rule twice.
    assert "Valid for about" in reply.text, reply.text
    assert "more minutes, until" in reply.text, reply.text

    stale = FakeHostRemoteControl(HostConnection.CONNECTED)
    stale.expires_in_minutes = -1
    expired = await _pair(_bot(stale))

    assert "expired" in expired.text, "an already-dead code must say so, not count down"


async def test_the_code_message_takes_itself_out_of_the_chat_on_the_next_interaction() -> None:
    """A code is read in seconds; after that it is a live credential in a chat history.

    The owner is told to delete it, and this stops that being their job. It cannot be tied to
    the copy itself -- `copy_text` is handled by the client and reports nothing back, so no
    bot can know a code was copied -- so the trigger is the next thing the owner does here,
    which in practice is the same moment.
    """
    control = FakeHostRemoteControl(HostConnection.CONNECTED)
    bot = _bot(control)
    chat = await _remote_screen(bot)
    token = await _pair_token(bot, chat)

    await bot.callback(chat.press(token), None)
    carrying = [m for m in chat.content_messages if "ZZZZ-9999" in m.text]
    assert len(carrying) == 1, "the code was not sent"

    # Any interaction at all: another command is the plainest one.
    await bot.remote_command(chat.message_update("/remote"), None)

    assert "ZZZZ-9999" not in " ".join(m.text for m in chat.content_messages), (
        "the pairing code is still in the chat after the owner moved on"
    )


async def test_a_failed_removal_is_not_forgotten() -> None:
    """`discard` answers whether the message is really gone, and a refusal must be kept.

    Dropping the id on a failure would leave a live secret in the chat with nothing left that
    could ever try again -- the one outcome worse than leaving it there deliberately.
    """
    control = FakeHostRemoteControl(HostConnection.CONNECTED)
    bot = _bot(control)
    chat = await _remote_screen(bot)
    await bot.callback(chat.press(await _pair_token(bot, chat)), None)
    tracked = bot._pairing_message
    assert tracked is not None

    async def refuse(_bot, _message_id):
        return False

    bot.view.discard = refuse
    await bot._release_pairing_code(chat.bot)

    assert bot._pairing_message == tracked, "a refused removal must stay on the books"
