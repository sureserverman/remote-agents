"""The Codex pairing code is rendered once and reaches nothing else.

A manual pairing code lets whoever holds it attach a phone to this machine's Codex daemon
until it expires. It is the sharpest instance of DEC-013 -- what a provider hands this
service is rendered, never stored -- because the ways a secret escapes are all the ways
nobody chose: a DEBUG log record written for an unrelated reason, an exception whose message
interpolates the object, a `repr` in a traceback frame a crash reporter walks.

So the test is written as an *absence over everything observable*, not as a check of the two
call sites that exist today. It captures logging at DEBUG across the whole logger tree,
drives the real adapter, and then asserts the string is in none of it.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest
from backends import CODEX_HOST, codex_host

from remote_agents.adapters.agents.codex.remote_control import (
    REMOTE_CONTROL_ARGV,
    CodexRemoteControl,
    CommandResult,
)
from remote_agents.adapters.agents.protocols import ProtocolError
from remote_agents.domain.models import ProfileId
from remote_agents.domain.remote_control import PairingCode

#: The secret this test hunts for. Distinctive enough that a substring match cannot be a
#: coincidence, and shaped like a real manual pairing code.
SECRET = "ZZZZ-9999"

EXPIRES = datetime(2026, 9, 3, 12, 0, tzinfo=UTC)

#: The one owner this bot answers, as every other Telegram test spells it.
_OWNER = 4242
_CHAT = 909

#: The spelling the real CLI prints, verified from `codex app-server generate-ts
#: --experimental` against the installed codex-cli 0.151.0: camelCase throughout.
PAIR_RESPONSE = json.dumps(
    {
        "pairingCode": "0000-0000",
        "manualPairingCode": SECRET,
        "environmentId": "env_test",
        "expiresAt": 1788436800,
    }
)


@dataclass
class RecordingRunner:
    """A runner that answers `pair` with the secret and records nothing else."""

    result: CommandResult
    calls: list[tuple[str, ...]] = field(default_factory=list)

    async def run(self, argv: tuple[str, ...], *, timeout: float) -> CommandResult:
        self.calls.append(argv)
        return self.result


def _minted(stdout: str = PAIR_RESPONSE, returncode: int = 0) -> CodexRemoteControl:
    runner = RecordingRunner(CommandResult(returncode=returncode, stdout=stdout, stderr=""))
    return CodexRemoteControl(runner=runner, settings=object())  # type: ignore[arg-type]


async def test_minting_a_pairing_code_writes_it_to_no_log_record(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Every logger, at DEBUG -- the level nobody remembers is on in development."""
    with caplog.at_level(logging.DEBUG):
        code = await _minted().pair()

    assert code.code == SECRET, "a test that never obtained the secret proves nothing"
    for record in caplog.records:
        assert SECRET not in record.getMessage(), record.name
        assert SECRET not in str(record.args or ""), record.name
    assert SECRET not in caplog.text


async def test_the_minted_object_does_not_carry_the_code_in_its_repr() -> None:
    """A `repr` reaches tracebacks and debugger dumps nobody decided to write it into."""
    code = await _minted().pair()

    assert isinstance(code, PairingCode)
    assert SECRET not in repr(code)
    assert SECRET not in str(code)
    assert SECRET not in f"{code}"
    assert SECRET not in "{}".format(code)  # noqa: UP032 -- the point is the format protocol


async def test_a_failed_mint_puts_nothing_of_what_codex_printed_in_the_exception() -> None:
    """The failure path is the one that interpolates, because failures want context."""
    runner = RecordingRunner(
        CommandResult(returncode=1, stdout=PAIR_RESPONSE, stderr=f"rejected code {SECRET}")
    )
    subject = CodexRemoteControl(runner=runner, settings=object())  # type: ignore[arg-type]

    with pytest.raises(ProtocolError) as raised:
        await subject.pair()

    assert SECRET not in str(raised.value)
    assert SECRET not in repr(raised.value)


async def test_a_malformed_mint_response_is_refused_without_quoting_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A response carrying the secret under an unexpected key must not be echoed back."""
    stdout = json.dumps({"pairingCode": SECRET, "expiresAt": 1788436800})

    with caplog.at_level(logging.DEBUG), pytest.raises(ProtocolError) as raised:
        await _minted(stdout=stdout).pair()

    assert SECRET not in str(raised.value)
    assert SECRET not in caplog.text


def test_the_pairing_argv_is_the_only_command_that_can_mint_one() -> None:
    """A second minting path would need a second argv; there is exactly one."""
    minting = [name for name, argv in REMOTE_CONTROL_ARGV.items() if "pair" in argv]
    assert minting == ["pair"], minting


# --- The two surfaces ------------------------------------------------------------------
#
# Everything above proves the adapter and the domain type keep the secret. These prove the
# two places it is deliberately *rendered* do not also keep it -- which is the harder claim,
# because a surface's job is to put the value on a screen.


def _surface_backend(code: str = SECRET, *, for_terminal: bool = False):
    """A backend whose host toggle mints `code`, with a store that records every write.

    `TuiContext` refuses a backend missing `sessions`, so the terminal case is handed a
    stand-in for the one field it checks -- the surface under test here is the pairing
    path, not the session list.
    """
    from backends import FakeHostRemoteControl, SessionUseCaseDouble, backend_for

    from remote_agents.domain.remote_control import HostConnection

    control = FakeHostRemoteControl(HostConnection.CONNECTED)
    control.pairing_code = code
    extra: dict[str, object] = {}
    if for_terminal:
        extra = {
            "sessions": SessionUseCaseDouble(),
            "projects": object(),
            "refresh_catalogue": tuple,
        }
    return control, backend_for(host_remote_controls=codex_host(control), **extra)


async def _press_pair(bot, chat=None):
    """Drive one real Pair press through `callback`, and answer the message it sent.

    Every test below called `bot._host_pair_reply(token, 1)` until 2026-09-04. That proved
    what the message would *say* and nothing about whether it could be delivered -- and it
    could not: the arguments carried `protect_content`, which `editMessageText` does not
    accept, so every press raised in production while these tests stayed green. Driving the
    real callback against `FakeChat` puts the delivery back under test.

    Answers `None` when nothing was sent apart, which is itself the assertion some of these
    tests want: a refusal is a screen, not a second message carrying a secret.
    """
    from fake_telegram import FakeChat

    chat = chat or FakeChat(chat_id=_CHAT, owner_id=_OWNER)
    if not chat.content_messages:
        await bot.remote_command(chat.message_update("/remote"), None)
    anchor = chat.messages[chat.content_messages[0].message_id]
    token = next(
        button.callback_data
        for row in anchor.reply_markup.inline_keyboard
        for button in row
        if "Pair" in button.text
    )
    before = {message.message_id for message in chat.content_messages}
    await bot.callback(chat.press(token), None)
    fresh = [message for message in chat.content_messages if message.message_id not in before]
    return (fresh[0] if fresh else None), chat


async def test_the_bot_renders_the_code_and_keeps_none_of_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The message carries it; the process must not."""
    from remote_agents.adapters.telegram.service import build_private_bot

    control, backend = _surface_backend()
    bot = build_private_bot(_OWNER, _CHAT, backend=backend)

    with caplog.at_level(logging.DEBUG):
        sent, _chat = await _press_pair(bot)

    assert sent is not None and SECRET in sent.text, (
        "a test that never rendered the secret proves nothing"
    )
    assert control.calls.count("pair") == 1
    # Everything that is not the one message.
    assert SECRET not in caplog.text
    for record in caplog.records:
        assert SECRET not in record.getMessage(), record.name
    assert SECRET not in repr(bot.callbacks)
    assert SECRET not in repr(backend.host_remote_controls)


async def test_the_bot_puts_no_control_under_the_secret_that_could_re_send_it() -> None:
    """A keyboard is the one affordance that turns a shown-once message into shown-again."""
    from remote_agents.adapters.telegram.service import build_private_bot

    _, backend = _surface_backend()
    bot = build_private_bot(_OWNER, _CHAT, backend=backend)
    sent, _chat = await _press_pair(bot)

    assert sent is not None, "no message carried the code"
    # The rule is about what a control can DO, not about whether one exists. It was
    # implemented as "no keyboard at all" until 2026-09-04, when a one-tap copy was added:
    # `copy_text` is resolved by the Telegram client, sends nothing to this bot, and so has
    # no callback to re-render anything. A callback button is still forbidden here, and that
    # is the half worth asserting -- it is the one that could put a second copy of a live
    # secret into the chat, possibly long after the owner stopped looking.
    for row in sent.reply_markup.inline_keyboard:
        for button in row:
            assert button.callback_data is None, (
                f"a callback under the secret can re-send it: {button.text!r}"
            )
            assert button.url is None, f"a link under the secret can carry it out: {button.text!r}"
    # And it is unforwardable, which only a real send can carry.
    assert sent.protect_content is True


def test_no_persistence_path_names_a_pairing_code() -> None:
    """Structural, over the whole store surface rather than over the writes one test made.

    A sweep, because "the fake store recorded no write" only proves the path this test took.
    The store's own modules are where a value would have to be named to be persisted at all.
    """
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[2] / "src" / "remote_agents"
    offenders = [
        f"{path.relative_to(root)}:{number}"
        for path in sorted((root / "adapters" / "sqlite").rglob("*.py"))
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if "pairing" in line.lower() or "PairingCode" in line
    ]
    offenders += [
        f"ports/session_store.py:{number}"
        for number, line in enumerate(
            (root / "ports" / "session_store.py").read_text(encoding="utf-8").splitlines(), 1
        )
        if "pairing" in line.lower() or "PairingCode" in line
    ]
    assert not offenders, f"a persistence module names the pairing code: {offenders}"


def test_the_activity_table_and_the_capture_path_cannot_carry_one() -> None:
    """The two other places provider text reaches durable storage in this project."""
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[2] / "src" / "remote_agents"
    for relative in ("agent_event.py", "application/captures.py", "application/activity.py"):
        text = (root / relative).read_text(encoding="utf-8")
        assert "PairingCode" not in text, relative
        assert "pairing" not in text.lower(), relative


def test_the_terminal_modal_holds_the_code_and_publishes_no_way_back_to_it() -> None:
    """Dismissed is gone: no snapshot baseline, no position, no re-open."""
    from remote_agents.adapters.tui.screens.confirm import ALL_CONFIRMS, HostPairingCodeModal
    from remote_agents.domain.remote_control import PairingCode

    modal = HostPairingCodeModal(PairingCode(code=SECRET, expires_at=EXPIRES), CODEX_HOST.title)

    assert SECRET in modal.rendered_code(), "a modal that never showed it proves nothing"
    assert SECRET not in repr(modal)
    assert getattr(HostPairingCodeModal, "position", "") == "", (
        "a snapshot baseline of this modal would be a secret in the repository"
    )
    assert HostPairingCodeModal not in ALL_CONFIRMS


def test_no_snapshot_baseline_contains_a_pairing_code() -> None:
    """The committed pictures of this surface, swept for the shape of a code.

    Written as a sweep of the baselines themselves rather than as a claim about which screens
    are registered, because the failure it guards against is a *file* -- and a file is what
    gets committed.
    """
    import pathlib
    import re

    baselines = pathlib.Path(__file__).resolve().parents[1] / "unit/adapters/tui/snapshots"
    # Bounded on both sides against `-` and word characters, so a UUID's inner groups do not
    # match: `deadbeef-0000-0000-...` is a session id the dashboards legitimately draw, and a
    # sweep that flags it is a sweep nobody keeps running.
    pattern = re.compile(r"(?<![\w-])[A-Z0-9]{4}-[A-Z0-9]{4}(?![\w-])")
    offenders = [
        f"{path.name}: {pattern.search(path.read_text(encoding='utf-8')).group()}"
        for path in sorted(baselines.glob("*.svg"))
        if pattern.search(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, f"a snapshot baseline holds something code-shaped: {offenders}"


# --- The failure path, which is where the logging actually happens -----------------------
#
# The success-path assertions above are green whether or not the failure path leaks, because
# the failure path is the only one that logs anything at all. That gap was real: both
# surfaces called `_LOG.exception`, which attaches `exc_info`, and a formatted record ends
# in `str(exception)` -- so an exception carrying the code put it in the log while
# `record.getMessage()` stayed clean. These drive that path.


async def test_a_failed_mint_puts_nothing_in_the_bot_s_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from remote_agents.adapters.telegram.service import build_private_bot

    control, backend = _surface_backend()
    control.fail_with = RuntimeError(f"relay refused code {SECRET}")
    bot = build_private_bot(_OWNER, _CHAT, backend=backend)

    with caplog.at_level(logging.DEBUG):
        sent, chat = await _press_pair(bot)

    # A failure is a screen, not a message of its own -- so the text is on the anchor, and
    # nothing was sent apart. Both halves matter: the second is the assertion that a failed
    # mint cannot have quietly delivered something.
    assert sent is None, "a failed mint must not send a message"
    text = chat.messages[chat.content_messages[0].message_id].text
    assert "no" in text.lower() and "pairing code" in text.lower(), (
        "the failure path was not actually driven"
    )
    # It must NOT claim nothing happened: `pair` can fail after the relay minted a live code
    # this process never rendered and cannot revoke, so "nothing changed" is the one sentence
    # an owner could act wrongly on.
    assert "expires on its own" in text
    assert SECRET not in text
    # `caplog.text` is the FORMATTED output, traceback included -- which is the whole point.
    assert SECRET not in caplog.text
    for record in caplog.records:
        assert SECRET not in record.getMessage(), record.name


async def test_a_failed_mint_puts_nothing_in_the_terminal_s_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.application.profiles import ProfileAvailability

    control, backend = _surface_backend(for_terminal=True)
    control.fail_with = RuntimeError(f"relay refused code {SECRET}")
    app = RemoteAgentsTui(
        TuiContext(
            backend=backend,
            profiles=(ProfileAvailability("codex", True),),
            attach_argv=lambda session_id: ("tmux",),
        )
    )

    class _Screen:
        def announce(self, message: str, **kwargs: object) -> None:
            self.said = message

        def awaiting(self, _message: str):
            from contextlib import asynccontextmanager

            @asynccontextmanager
            async def _nothing():
                yield

            return _nothing()

    screen = _Screen()
    with caplog.at_level(logging.DEBUG):
        await app.pair_host_remote_control(ProfileId("codex"), screen)  # type: ignore[arg-type]

    assert getattr(screen, "said", ""), "the failure path was not actually driven"
    assert SECRET not in screen.said
    assert SECRET not in caplog.text
    for record in caplog.records:
        assert SECRET not in record.getMessage(), record.name


async def test_the_bot_will_not_mint_against_a_reading_that_has_gone_stale() -> None:
    """The button was drawn a screen ago; the link may have dropped since.

    The terminal re-reads before minting and the bot did not, so a press against a stale
    CONNECTED screen would mint a live code on a host the policy says may not be paired.
    """
    from remote_agents.adapters.telegram.service import build_private_bot
    from remote_agents.domain.remote_control import HostConnection

    control, backend = _surface_backend()
    bot = build_private_bot(_OWNER, _CHAT, backend=backend)
    from fake_telegram import FakeChat

    chat = FakeChat(chat_id=_CHAT, owner_id=_OWNER)
    await bot.remote_command(chat.message_update("/remote"), None)

    control.connection = HostConnection.DISABLED  # the link drops before the press lands

    sent, chat = await _press_pair(bot, chat)

    assert control.calls.count("pair") == 0, "a stale press minted a live code"
    assert sent is None, "a refused press must not send a message"
    assert SECRET not in chat.messages[chat.content_messages[0].message_id].text


def test_a_code_carrying_markup_cannot_crash_the_screen_that_shows_it() -> None:
    """`[` is printable, so the upstream validator admits it; Textual's markup would not."""
    from remote_agents.adapters.tui.screens.confirm import HostPairingCodeModal
    from remote_agents.domain.remote_control import PairingCode

    modal = HostPairingCodeModal(
        PairingCode(code="[bold]ZZZZ", expires_at=EXPIRES), CODEX_HOST.title
    )
    widget = next(iter(modal.compose()))

    assert getattr(widget, "_render_markup", True) is False or widget._content_type != "markup", (
        "the one screen whose job is to show provider text renders it as markup"
    )


# --- The one the "no keyboard" assertion could not see -----------------------------------


async def test_the_live_view_never_re_sends_the_pairing_message_by_itself() -> None:
    """`move_to_bottom` re-sends the last remembered screen with no press involved.

    It runs once per activity-notification pass, to keep the menu reachable below whatever
    notifications have arrived since. That is right for a menu and catastrophic for a
    secret: the pairing reply was remembered like any other screen, so the next pass sent the
    code again as a brand new message with its own push notification, under a line that said
    "shown once" -- and again on every pass after that, for as long as it stayed the live
    view. Reproduced end to end before the fix.

    The existing assertion that the message carries no keyboard could not see this. It tests
    the mechanism the author had in mind; the re-send path was never the keyboard.
    """
    from remote_agents.adapters.telegram.service import build_private_bot

    control, backend = _surface_backend()
    boundary = build_private_bot(_OWNER, _CHAT, backend=backend)

    sent, chat = await _press_pair(boundary)
    assert sent is not None and SECRET in sent.text, (
        "a test that never rendered the secret proves nothing"
    )
    carrying_before = [message for message in chat.content_messages if SECRET in message.text]
    assert len(carrying_before) == 1, "the code should be in exactly one message"

    # One activity-notification pass, which is what actually re-sent the code before.
    await boundary.view.move_to_bottom(chat.bot)

    carrying_after = [message for message in chat.content_messages if SECRET in message.text]
    assert len(carrying_after) == 1, (
        f"the live view re-sent the pairing code with no press: "
        f"{len(carrying_after)} messages carry it"
    )
    # The property is now structural rather than a flag: `move_to_bottom` re-sends the last
    # thing the live view *remembered*, and the code is never given to the live view at all --
    # it is sent apart. Asserted here through the whole path rather than by reading the flag,
    # because the flag was the old mechanism and this test outlives it.
    assert SECRET not in str(boundary.view._last_arguments)


async def test_a_remembered_screen_is_still_re_sent_so_the_guard_is_not_vacuous() -> None:
    """The mechanism still works for the screens it exists for -- menus, not secrets."""
    from remote_agents.adapters.telegram.live_view import ChatViewStore, LiveView
    from remote_agents.adapters.telegram.service import build_private_bot

    class _Bot:
        def __init__(self) -> None:
            self.sent: list[dict] = []

        async def edit_message_text(self, **_kw: object) -> None:
            return None

        async def send_message(self, **kw: object):
            self.sent.append(kw)

            class _Message:
                message_id = 201

            return _Message()

        async def delete_message(self, **_kw: object) -> None:
            return None

    _, backend = _surface_backend()
    boundary = build_private_bot(_OWNER, _CHAT, backend=backend)
    ordinary = await boundary.settings.host_reply()
    anchors = ChatViewStore()
    anchors.record_anchor(_CHAT, 100)
    view = LiveView(chat_id=_CHAT, anchors=anchors, callbacks=boundary.callbacks)
    bot = _Bot()

    from remote_agents.adapters.telegram.service import _reply_arguments

    await view.render(bot, _reply_arguments(ordinary), retire=True)
    await view.move_to_bottom(bot)

    assert bot.sent, "move_to_bottom stopped working for the screens it is for"


def test_the_pairing_action_is_the_one_the_live_view_must_not_remember() -> None:
    """Named in one place, so a second secret-bearing screen is a deliberate addition."""
    from remote_agents.adapters.telegram.service import _UNREMEMBERED_ACTIONS

    assert _UNREMEMBERED_ACTIONS == frozenset({"host.remote.pair"})


# --- OpenCode's one-time pairing link --------------------------------------------------

OPENCODE_LINK_SECRET = "http://127.0.0.1:49374/auth/connect/OPENCODE-SECRET-LINK"


def test_the_opencode_link_modal_is_ephemeral_unbaselined_and_clears_the_link() -> None:
    from remote_agents.adapters.tui.screens.confirm import (
        ALL_CONFIRMS,
        OpenCodePairingLinkModal,
    )
    from remote_agents.ports.host_pairing import PairingLink

    modal = OpenCodePairingLinkModal(PairingLink(OPENCODE_LINK_SECRET), remote=False)

    rendered = modal.rendered_link()
    assert OPENCODE_LINK_SECRET in rendered, "a modal that never showed the link proves nothing"
    assert "local-only" in rendered
    assert "phone pairing link" not in rendered
    assert OPENCODE_LINK_SECRET not in repr(modal)
    assert getattr(OpenCodePairingLinkModal, "position", "") == "", (
        "a snapshot baseline of this modal would put a pairing link in the repository"
    )
    assert OpenCodePairingLinkModal not in ALL_CONFIRMS
    widget = next(iter(modal.compose()))
    assert getattr(widget, "_render_markup", True) is False or widget._content_type != "markup"
    modal._forget()
    assert OPENCODE_LINK_SECRET not in modal.rendered_link()


def test_no_snapshot_baseline_contains_an_opencode_connect_link() -> None:
    import pathlib

    baselines = pathlib.Path(__file__).resolve().parents[1] / "unit/adapters/tui/snapshots"
    offenders = [
        path.name
        for path in sorted(baselines.glob("*.svg"))
        if "/auth/connect/" in path.read_text(encoding="utf-8")
    ]
    assert not offenders, f"a snapshot baseline holds a pairing link: {offenders}"


async def test_the_default_pair_screen_withholds_remote_exposure_and_keeps_local_link_secret(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from remote_agents.application import host_remote_control as host_remote_control_module

    monkeypatch.setattr(host_remote_control_module, "REMOTE_EXPOSURE_QUALIFIED", False)
    from backends import FakeHostPairingService, backend_for
    from fake_telegram import FakeChat

    from remote_agents.adapters.telegram.presenters import unpadded
    from remote_agents.adapters.telegram.service import build_private_bot
    from remote_agents.application.host_remote_control import OPENCODE_PAIRING_TITLE

    chat = FakeChat(chat_id=_CHAT, owner_id=_OWNER)
    pairing = FakeHostPairingService()
    secret_link = pairing.local_link
    boundary = build_private_bot(_OWNER, _CHAT, backend=backend_for(host_pairing=pairing))
    sent: list[dict] = []

    async def send_apart(_bot, arguments):
        sent.append(arguments)
        return 951

    boundary.view.send_apart = send_apart

    def token(message, label: str) -> str:
        for row in message.reply_markup.inline_keyboard:
            for button in row:
                if label in unpadded(button.text):
                    return button.callback_data
        raise AssertionError(f"no {label} button")

    with caplog.at_level(logging.DEBUG):
        await boundary.pair_command(chat.message_update("/pair"), None)
        anchor = chat.content_messages[0].message_id
        assert OPENCODE_PAIRING_TITLE in chat.messages[anchor].text
        labels = [
            unpadded(button.text)
            for row in chat.messages[anchor].reply_markup.inline_keyboard
            for button in row
        ]
        assert not any("Expose and pair" in label for label in labels)
        # One press mints the link (DEC-169); a second tap on the same button mints nothing.
        pressed = token(chat.messages[anchor], "Mint local-only link")
        await boundary.callback(chat.press(pressed), None)
        await boundary.callback(chat.press(pressed, on=anchor), None)

    links = [item for item in sent if "auth/connect" in item["text"]]
    assert len(links) == 1 and secret_link in links[0]["text"]
    assert links[0]["protect_content"] is True
    assert secret_link not in caplog.text
    assert secret_link not in chat.messages[anchor].text


async def test_the_opencode_remote_link_is_never_logged(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from remote_agents.application import host_remote_control as host_remote_control_module

    monkeypatch.setattr(host_remote_control_module, "REMOTE_EXPOSURE_QUALIFIED", True)
    from backends import FakeHostPairingService, backend_for
    from fake_telegram import FakeChat

    from remote_agents.adapters.telegram.presenters import unpadded
    from remote_agents.adapters.telegram.service import build_private_bot
    from remote_agents.application.host_remote_control import OPENCODE_PAIRING_TITLE

    chat = FakeChat(chat_id=_CHAT, owner_id=_OWNER)
    pairing = FakeHostPairingService()
    secret_link = pairing.remote_link
    boundary = build_private_bot(_OWNER, _CHAT, backend=backend_for(host_pairing=pairing))
    sent: list[dict] = []

    async def send_apart(_bot, arguments):
        sent.append(arguments)
        return 950

    boundary.view.send_apart = send_apart

    def token(message, label: str) -> str:
        for row in message.reply_markup.inline_keyboard:
            for button in row:
                if label in unpadded(button.text):
                    return button.callback_data
        raise AssertionError(f"no {label} button")

    with caplog.at_level(logging.DEBUG):
        await boundary.pair_command(chat.message_update("/pair"), None)
        anchor = chat.content_messages[0].message_id
        assert OPENCODE_PAIRING_TITLE in chat.messages[anchor].text
        await boundary.callback(chat.press(token(chat.messages[anchor], "Expose and pair")), None)

    links = [item for item in sent if "auth/connect" in item["text"]]
    assert len(links) == 1 and secret_link in links[0]["text"]
    # Copyable on purpose (it has to reach the phone), but its preview is off: Telegram
    # fetching one would open the one-time link before the owner does.
    assert links[0].get("protect_content", False) is False
    assert links[0]["link_preview_options"].is_disabled is True
    assert secret_link not in caplog.text
    assert secret_link not in chat.messages[anchor].text


# --- The code of a phone that asks Grok to pair (BL-173) -------------------------------------


def _asking_phone_backend(tmp_path):
    """Grok's own switch over a panel with one asking phone, and the files it may write."""
    from backends import SessionUseCaseDouble, backend_for
    from grok_panel_pane import no_wait
    from grok_phone_panel import Phone, PhonePane

    from remote_agents.adapters.agents.cursor.remote_control import host_remote_control
    from remote_agents.application.host_remote_control import HostRemoteControlService
    from remote_agents.application.reconcile import SessionLocks

    class Keys:
        def __init__(self) -> None:
            self.claimed: list[str] = []

        async def claim_idempotency_key(self, key: str) -> bool:
            self.claimed.append(key)
            return True

    spec, pane, keys = host_remote_control(), PhonePane(Phone("One", SECRET)), Keys()
    spec.control._sleep = no_wait
    spec.control.bind_pane(pane, lock=tmp_path / "grok.lock", reading=tmp_path / "grok.reading")
    service = HostRemoteControlService(spec, keys, SessionLocks())
    backend = backend_for(
        host_remote_controls={ProfileId("cursor-agent"): service},
        sessions=SessionUseCaseDouble(),
        projects=object(),
        refresh_catalogue=tuple,
    )
    return backend, pane, keys


def _nowhere(tmp_path, caplog, *held: object) -> None:
    assert SECRET not in caplog.text
    assert all(SECRET not in repr(one) for one in held)
    written = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert written, "the switch wrote nothing, so this proves nothing"
    assert all(SECRET.encode() not in path.read_bytes() for path in written)


async def test_an_asking_phone_s_code_is_in_one_bot_message_that_removes_itself(
    tmp_path, caplog
) -> None:
    from fake_telegram import FakeChat

    from remote_agents.adapters.telegram.service import build_private_bot

    backend, pane, keys = _asking_phone_backend(tmp_path)
    bot = build_private_bot(_OWNER, _CHAT, backend=backend)
    chat = FakeChat(chat_id=_CHAT, owner_id=_OWNER)
    await bot.remote_command(chat.message_update("/remote"), None)
    anchor = chat.content_messages[0].message_id

    def press(word: str):
        rows = chat.messages[anchor].reply_markup.inline_keyboard
        return next(b.callback_data for row in rows for b in row if word in b.text)

    with caplog.at_level(logging.DEBUG):
        await bot.callback(chat.press(press("Phones asking")), None)
        carrying = [m for m in chat.content_messages if SECRET in m.text]
        assert [m.message_id == anchor for m in carrying] == [False], "once, and not in the view"
        assert carrying[0].protect_content is True
        assert not carrying[0].reply_markup.inline_keyboard, "a button under a code"
        assert SECRET not in str(chat.messages[anchor].reply_markup)
        await bot.callback(chat.press(press("Approve")), None)
    assert pane.phones[0].paired
    assert not [m for m in chat.content_messages if SECRET in m.text], "it outlived the answer"
    _nowhere(tmp_path, caplog, bot.callbacks, backend.host_remote_controls, keys.claimed)


@pytest.mark.parametrize("shown", ("code", "link", "phones"))
async def test_the_palette_cannot_photograph_a_dialog_that_shows_a_secret(shown) -> None:
    """Its key closes the dialog and the secret with it. Textual asks the app's own priority
    binding first, so the dialog's alone did nothing and Save Screenshot was two keys away."""
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.adapters.tui.screens.confirm import (
        HostPairingCodeModal,
        HostPhonesModal,
        OpenCodePairingLinkModal,
    )
    from remote_agents.domain.remote_control import PairingLook, PairingRequest
    from remote_agents.ports.host_pairing import PairingLink

    modal, text = {
        "code": lambda: (
            one := HostPairingCodeModal(PairingCode(SECRET, EXPIRES), "Title"),
            one.rendered_code,
        ),
        "link": lambda: (
            one := OpenCodePairingLinkModal(
                PairingLink(f"http://127.0.0.1/{SECRET}"), remote=False
            ),
            one.rendered_link,
        ),
        "phones": lambda: (
            one := HostPhonesModal(PairingLook((PairingRequest("k", "One", SECRET),)), "Title"),
            one.rendered_phones,
        ),
    }[shown]()
    assert SECRET in text()
    _, backend = _surface_backend(for_terminal=True)
    app = RemoteAgentsTui(TuiContext(backend=backend, profiles=(), attach_argv=lambda _: ()))
    async with app.run_test() as pilot:
        await pilot.pause()
        beneath = app.screen
        app.push_screen(modal)
        await pilot.pause()
        await pilot.press("ctrl+p")
        await pilot.pause()
        assert app.screen is beneath and SECRET not in text()


async def test_the_console_forgets_an_asking_phone_s_code_with_its_dialog(tmp_path, caplog) -> None:
    import asyncio

    from tui_feedback import announcements

    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.adapters.tui.screens.confirm import ALL_CONFIRMS, HostPhonesModal

    backend, pane, keys = _asking_phone_backend(tmp_path)
    app = RemoteAgentsTui(TuiContext(backend=backend, profiles=(), attach_argv=lambda _: ()))
    with caplog.at_level(logging.DEBUG):
        async with app.run_test(size=(120, 60)) as pilot:
            await pilot.pause()
            await app.show_settings()
            await pilot.pause()
            await app.workers.wait_for_complete()
            asked = app.screen.press_host_phones(ProfileId("cursor-agent"))
            press = asyncio.create_task(asked)
            for _ in range(200):
                await pilot.pause(0.01)
                if isinstance(app.screen, HostPhonesModal):
                    break
            modal = app.screen
            assert isinstance(modal, HostPhonesModal) and SECRET in modal.rendered_phones()
            # The command palette can save a picture of the screen, so its key closes this one.
            await pilot.press("ctrl+p")
            await asyncio.wait_for(press, 10)
            assert SECRET not in modal.rendered_phones()
            assert all(SECRET not in said for said in announcements(app))
    assert not pane.phones[0].paired
    assert getattr(HostPhonesModal, "position", "") == "" and HostPhonesModal not in ALL_CONFIRMS
    _nowhere(tmp_path, caplog, modal, backend.host_remote_controls, keys.claimed)
