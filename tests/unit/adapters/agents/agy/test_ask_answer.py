"""Antigravity's command card is answered by its own digit, for the command its hook noted."""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from ask_rule import ask_rule
from interrupt_pane import InterruptPane

from remote_agents.adapters.agents.activity_spool import spool_agent_event
from remote_agents.adapters.agents.agy.ask_answer import AgyAskAnswers
from remote_agents.adapters.agents.agy.ask_card import card_on
from remote_agents.adapters.agents.ask_notes import FileAskNotes
from remote_agents.adapters.agents.hook_licences import hook_licence
from remote_agents.application.ask_answers import AskOutcome, out_of_sight, shown_whole
from remote_agents.ports.agent_control import PermissionAnswer
from remote_agents.ports.ask_answer import AskDelivery, AskUnreadable
from remote_agents.ports.ask_notes import (
    ASIDE_CALLS_KEPT,
    CALLS_KEPT,
    MAXIMUM_COMMAND_CHARACTERS,
)
from remote_agents.ports.session_identity import SESSION_ID_VARIABLE

from .test_hooks import COMMAND, COPY, SUBAGENTS, a_call, an_edit, drawn, pane, saved

ONCE, REJECT, ALWAYS = PermissionAnswer.ONCE, PermissionAnswer.REJECT, PermissionAnswer.ALWAYS
CARD = drawn("command_card")
_ROWS = CARD[CARD.index("   cp hello.txt copy-of") : CARD.index("\n\n\x1b[1mRun this command?")]
START = datetime(2026, 12, 24, tzinfo=UTC)


def a_card(*rows: str) -> str:
    """The saved card with these rows for its command, the first behind the card's own indent."""
    return CARD.replace(_ROWS, "\n".join(("   " + rows[0], *rows[1:])))


class Agy:
    """Antigravity on one managed pane, its calls noted by its hook."""

    def __init__(self, tmp_path: Path, before: str = CARD, after: str = "", **more) -> None:
        self.pane = InterruptPane(
            tmp_path, "agy", before, after or pane("busy"), marked=False, **more
        )
        self.agent = AgyAskAnswers(FileAskNotes(tmp_path), self.pane.terminal, gone_within=0.4)
        self._home, self._calls = tmp_path, 0

    def call(self, *payloads: dict[str, object], nested: bool = False) -> Agy:
        """`nested`: from an `agy` that a command of the session runs, in a terminal session of its
        own (measured 2026-12-24)."""
        for payload in payloads:
            self._calls += 1
            spool_agent_event(
                io.BytesIO(json.dumps(payload).encode()),
                activity_directory=self._home,
                licence=lambda: hook_licence("agy"),
                hook_name="agy",
                environment={SESSION_ID_VARIABLE: str(self.pane.session_id)},
                now=lambda: START + timedelta(seconds=self._calls),
                terminal=lambda: 2 if nested else 1,
            )
        return self

    @property
    def notes(self):
        return FileAskNotes(self._home).latest(str(self.pane.session_id))

    def runs(self, *commands: str) -> Agy:
        return self.call(*(a_call("run_command", CommandLine=command) for command in commands))

    async def ask(self):
        return await self.agent.pending_permission(self.pane.session_id)

    async def left_to_the_pane(self) -> bool:
        """No command is shown, so no surface has a button. It may be told that one waits."""
        if await self.unknown():
            return True
        ask = await self.ask()
        return ask is None or shown_whole(ask) is None

    async def unknown(self) -> bool:
        try:
            await self.ask()
        except AskUnreadable:
            return True
        return False

    async def press(self, ask, answer=ONCE) -> AskDelivery:
        return await self.agent.answer_permission(
            self.pane.session_id, ask.request_id, answer, expected=ask
        )


@pytest.mark.parametrize("card", ["command_card", "command_card_50"])
@pytest.mark.parametrize(
    ("answer", "after", "key"),
    [(ONCE, "busy", "1"), (REJECT, "command_card_declined", "4")],
)
async def test_a_whole_command_card_can_be_answered(tmp_path, card, answer, after, key) -> None:
    agy = Agy(tmp_path, drawn(card), pane(after)).call(COMMAND)
    ask = await agy.ask()
    assert (ask.action, ask.resources) == ("Command", (COPY,))

    assert await agy.press(ask, answer) is AskDelivery.TAKEN
    assert agy.pane.keys == [key]


async def test_a_command_keeps_its_line_breaks(tmp_path) -> None:
    command = "cat <<'EOF' > a.txt\n  one\n\ntwo\nEOF"
    agy = Agy(tmp_path, a_card(*command.split("\n"))).runs(command)

    assert (await agy.ask()).resources == (command,)


@pytest.mark.parametrize(
    "noted",
    [
        [],
        ["cp hello.txt other.txt"],
        [COPY + " && rm -r x"],
        [COPY[:-4]],
        [COPY.replace("hello.txt copy", "hello.txt  copy")],
        [COPY.replace(" && ls", "\n&& ls")],
        [COPY.replace(" finished", "\nfinished").replace("echo", "ech o")],
    ],
    ids=["none", "another", "longer", "shorter", "more spaces", "a line break", "a space"],
)
async def test_a_card_without_its_note_is_left_to_the_pane(tmp_path, noted) -> None:
    assert await Agy(tmp_path).runs(*noted).left_to_the_pane()


async def test_a_break_the_width_does_not_ask_for_is_a_line_break(tmp_path) -> None:
    """Two commands, though a card shows them alike but for where a row ends."""
    agy = Agy(tmp_path, a_card("echo a", "rm b")).runs("echo a rm b")
    assert await agy.left_to_the_pane()

    assert (await agy.runs("echo a\nrm b").ask()).resources == ("echo a\nrm b",)


async def test_a_card_with_more_than_the_note_is_left_to_the_pane(tmp_path) -> None:
    for number, rows in enumerate((("echo a", "rm b"), ("echo a", "", "rm b"))):
        agy = Agy(tmp_path / str(number), a_card(*rows)).runs("echo a")
        assert await agy.left_to_the_pane()


async def test_spaces_at_the_end_of_a_line_are_not_drawn(tmp_path) -> None:
    agy = Agy(tmp_path, a_card("echo a", "", "echo b")).runs("echo a  \n   \necho b \n")
    assert (await agy.ask()).resources == ("echo a  \n   \necho b \n",)


async def test_a_card_without_its_own_indent_is_another_card(tmp_path) -> None:
    card = a_card("echo a").replace("   echo a", "echo a")
    assert await Agy(tmp_path, card).runs("echo a").left_to_the_pane()


_ALPHABET = " ".join("abcdefghijklmnopqrstuvwxyz")
#: What the saved card at 80 columns was drawn for: 1.6.4 wraps it six columns before the edge, and
#: starts a new row after a word that it had to break.
WRAPPED = f"cp /dev/null made.txt && echo {_ALPHABET} {_ALPHABET} {'0123456789' * 10} {_ALPHABET}"


async def test_a_real_card_that_wraps_four_times_is_the_command_it_was_drawn_for(tmp_path) -> None:
    card = pane("command_card_wrapped_80_styled")
    assert (await Agy(tmp_path, card).runs(WRAPPED).ask()).resources == (WRAPPED,)
    for number, other in enumerate((WRAPPED[:-2], WRAPPED + " x", WRAPPED.replace("9 a", "9a"))):
        assert await Agy(tmp_path / str(number), card).runs(other).left_to_the_pane()


async def test_a_card_that_takes_the_owners_words_gets_no_key(tmp_path) -> None:
    """After `Tab` a digit would be typed into them."""
    amended = pane("command_card_amend_80_styled")
    assert await Agy(tmp_path, amended).runs(WRAPPED).left_to_the_pane()

    agy = Agy(tmp_path / "later", pane("command_card_wrapped_80_styled"), amended).runs(WRAPPED)
    assert await agy.press(await agy.ask()) is AskDelivery.UNCONFIRMED


@pytest.mark.parametrize(
    "beside",
    [
        "rm -r x\x1b[2K\x1b[1Gecho a",
        "rm -r x\recho a",
        "\techo a",
        "echo a\u200b",
        "echo a\u0301",
        "echo a\u3000",
        "echo a" + "\u200b" * MAXIMUM_COMMAND_CHARACTERS,
    ],
    ids=["escapes", "a return", "a tab", "no width", "laid over", "a wide space", "too long"],
)
async def test_a_command_that_may_be_drawn_like_another_leaves_both_to_the_pane(
    tmp_path, beside
) -> None:
    for number, commands in enumerate((("echo a", beside), (beside, "echo a"))):
        agy = Agy(tmp_path / str(number), a_card("echo a")).runs(*commands)
        assert await agy.left_to_the_pane()


@pytest.mark.parametrize("command", ["go test ./...", "git log main...", "echo waiting..."])
async def test_a_command_may_end_like_a_card_that_is_cut(tmp_path, command) -> None:
    ask = await Agy(tmp_path, a_card(command)).runs(command, "git push").ask()
    assert ask.resources == (command,)


@pytest.mark.parametrize(
    "other", ["go test ./pkg && rm -r x", "go test ./\tpkg", "go test ./" + "x" * 2000]
)
async def test_a_card_that_may_be_cut_from_another_command_is_left_to_the_pane(
    tmp_path, other
) -> None:
    for number, commands in enumerate((("go test ./...", other), (other, "go test ./..."))):
        agy = Agy(tmp_path / str(number), a_card("go test ./...")).runs(*commands)
        assert await agy.left_to_the_pane()
    assert await Agy(tmp_path / "cut", a_card("go test ./...")).runs(other).left_to_the_pane()


@pytest.mark.parametrize("beside", ['printf "a\tb"', "echo \u26a0\ufe0f", "echo e\u0301"])
async def test_a_command_that_cannot_look_like_this_one_leaves_it(tmp_path, beside) -> None:
    assert (await Agy(tmp_path, a_card("rm -r x")).runs(beside, "rm -r x").ask()).resources


@pytest.mark.parametrize(
    ("command", "drawn"),
    [
        ('printf "a\tb"', 'printf "a       b"'),
        ("echo \u26a0\ufe0f", "echo \u26a0\ufe0f"),
        ("echo e\u0301", "echo e\u0301"),
        ("echo\u200b a", "echo a"),
    ],
    ids=["a tab", "a sign with a style", "an accent of its own", "no width"],
)
async def test_a_command_with_signs_that_a_screen_hides_says_where_to_answer_it(
    tmp_path, command, drawn
) -> None:
    ask = await Agy(tmp_path, a_card(drawn)).runs(command).ask()
    assert ask.resources == () and shown_whole(ask) is None
    assert await Agy(tmp_path / "again", a_card(drawn)).runs(command).press(ask) is (
        AskDelivery.NOT_SENT
    )


def _model_call(number: int, **ids: str) -> dict[str, object]:
    return saved("pre_invocation", invocationNum=number, **ids)


async def test_a_call_of_an_earlier_step_is_not_this_card(tmp_path) -> None:
    """The command was run, and the model asked again. A card like it is about another call, whose
    note is missing."""
    agy = Agy(tmp_path).call(_model_call(0), COMMAND)
    assert await agy.ask() is not None

    for number in (1, 0):
        agy.call(COMMAND, _model_call(number))
        assert await agy.left_to_the_pane()
        assert (await agy.call(COMMAND).ask()).resources == (COPY,)


async def test_another_agents_model_call_leaves_this_card_its_note(tmp_path) -> None:
    agy = Agy(tmp_path).call(_model_call(0), COMMAND, SUBAGENTS)
    other = {"conversationId": "another", "rootConversationId": "another"}
    ask = await agy.ask()
    for ids in (other, {"conversationId": "a-subagent"}):
        for number in (0, 1):
            call = _model_call(number, **ids)
            assert await agy.call(call, nested=ids is other).ask() == ask

    agy.call(_model_call(1))
    assert [note.aside for note in agy.notes] == [True], "a subagent's card may still stand"


ANOTHER = {"conversationId": "another", "rootConversationId": "another"}


async def test_a_refusal_ends_the_turn_so_that_the_next_conversation_is_the_session_s(
    tmp_path,
) -> None:
    """Antigravity ends the turn and no hook tells of it. With the turn's mark left standing, what
    `/clear` opens counted as another's, and its cards had no buttons."""
    agy = Agy(tmp_path, after=pane("command_card_declined")).call(_model_call(0), COMMAND)
    assert agy.pane.started is not None
    assert await agy.press(await agy.ask(), REJECT) is AskDelivery.TAKEN
    assert agy.pane.started is None

    agy.call(saved("session_start", **ANOTHER), _model_call(0, **ANOTHER), COMMAND | ANOTHER)
    agy.pane.keys.clear()
    assert (await agy.ask()).resources == (COPY,)


@pytest.mark.parametrize(
    ("answer", "after"), [(REJECT, "busy"), (REJECT, "edit_card"), (ONCE, "command_card_declined")]
)
async def test_a_turn_that_goes_on_keeps_its_mark(tmp_path, answer, after) -> None:
    agy = Agy(tmp_path, after=pane(after)).call(_model_call(0), COMMAND)
    assert await agy.press(await agy.ask(), answer) is AskDelivery.TAKEN
    assert agy.pane.started is not None


async def test_a_turn_that_began_while_a_refusal_settled_keeps_its_mark(tmp_path) -> None:
    def begin(shown: InterruptPane) -> None:
        if shown.keys:
            shown.markers.start(str(shown.session_id), owner="the-next")

    agy = Agy(tmp_path, after=pane("command_card_declined"), on_capture=begin)
    ask = await agy.call(_model_call(0), COMMAND).ask()
    assert await agy.press(ask, REJECT) is AskDelivery.TAKEN
    assert agy.pane.started is not None


async def test_another_agents_call_is_not_what_a_card_asks(tmp_path) -> None:
    agy = Agy(tmp_path).call(_model_call(0), COMMAND | ANOTHER)
    assert await agy.left_to_the_pane()


@pytest.mark.parametrize("later", [COMMAND | ANOTHER, _model_call(0, **ANOTHER)])
async def test_a_card_drawn_like_the_call_of_another_agent_is_uncertain(tmp_path, later) -> None:
    """It runs what a card draws alike: a line break where the width broke the row, and so a second
    command."""
    broken = COPY.replace("echo finished", "echo\nfinished")
    asks = a_call("run_command", CommandLine=broken) | ANOTHER
    agy = Agy(tmp_path).call(_model_call(0), COMMAND)
    agy.call(_model_call(0, **ANOTHER), asks, nested=True)

    assert [note.aside for note in agy.notes] == [False, True]
    assert await agy.unknown()
    assert await agy.call(later, nested=True).unknown()


async def test_the_next_conversation_is_the_session_s_though_no_end_was_told(tmp_path) -> None:
    """No in the pane, then `/clear`, before anybody looked. The same command is a new request, and
    the old Allow never answers it; another one has its buttons too."""
    agy = Agy(tmp_path).call(_model_call(0), COMMAND)
    ask = await agy.ask()
    agy.call(saved("session_start", **ANOTHER), _model_call(0, **ANOTHER), COMMAND | ANOTHER)

    assert (await agy.ask()).resources == (COPY,)
    assert await ask_rule(agy.agent).answer(agy.pane.session_id, ask, ONCE) is AskOutcome.GONE
    assert agy.pane.keys == []

    agy.pane.before = a_card("git push")
    agy.call(_model_call(0, **ANOTHER)).call(
        a_call("run_command", CommandLine="git push") | ANOTHER
    )
    assert (await agy.ask()).resources == ("git push",)


async def test_another_agents_call_that_may_be_drawn_like_this_one_leaves_it(tmp_path) -> None:
    agy = Agy(tmp_path).call(_model_call(0), COMMAND)
    ask = await agy.ask()
    for command, left in (("\techo a", False), ("\t" + COPY, True)):
        agy.call(a_call("run_command", CommandLine=command) | ANOTHER)
        assert await agy.unknown() is left
    assert ask.resources == (COPY,)


@pytest.mark.parametrize(("ids", "kept"), [({}, CALLS_KEPT), (ANOTHER, ASIDE_CALLS_KEPT)])
async def test_more_calls_than_are_kept_leave_the_card_to_the_pane(tmp_path, ids, kept) -> None:
    others = [a_call("run_command", CommandLine=f"echo {number}") | ids for number in range(kept)]
    agy = Agy(tmp_path).call(_model_call(0), COMMAND, *others[: kept - 1 - (not ids)])
    assert (await agy.ask()).resources
    assert await agy.call(others[-1]).left_to_the_pane()


async def test_a_word_longer_than_the_pane_is_broken_inside(tmp_path) -> None:
    word = "x" * 150
    card = a_card("echo", word[:100], word[100:])
    assert (await Agy(tmp_path, card).runs(f"echo {word}").ask()).resources == (f"echo {word}",)


async def test_a_word_that_only_just_fits_the_pane_is_broken_too(tmp_path) -> None:
    """By its answer and by its notice alike."""
    word = "x" * 97
    card = a_card("echo", word[:94], word[94:])
    assert card_on(card).shows(f"$ echo {word}")
    assert (await Agy(tmp_path, card).runs(f"echo {word}").ask()).resources == (f"echo {word}",)


async def test_a_word_that_the_row_had_room_for_was_not_wrapped(tmp_path) -> None:
    """94 columns of these 100 are filled before a row is broken."""
    for width, room in ((94, True), (95, False)):
        row, word = "x" * (width - 8), "rm"
        agy = Agy(tmp_path / str(width), a_card(f"a {row}", word)).runs(f"a {row} {word}")
        assert await agy.left_to_the_pane() is room


async def test_a_card_that_fits_two_commands_is_left_to_the_pane(tmp_path) -> None:
    """The row ends where the width asks for it: a space stood there, or a line break."""
    broken = COPY.replace("echo finished", "echo\nfinished")
    assert broken != COPY

    assert await Agy(tmp_path).runs(COPY, broken).left_to_the_pane()


_OPTIONS = CARD[CARD.index("> 1. Yes") : CARD.index("\n\n  ↑/↓ Navigate · tab")]


@pytest.mark.parametrize(
    "cut",
    [
        CARD[CARD.index("\x1b[1mRequesting") :],
        CARD[CARD.rindex("finished-with-the-copy\n\n") :],
        CARD.replace("\x1b[1mRun this command?\x1b[0m\n", ""),
        CARD.replace("> 1. Yes, run command\n", ""),
        CARD.replace("  4. No, cancel\n", ""),
        CARD.replace("  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command\n", ""),
    ],
    ids=["its header", "its command", "its question", "1", "4", "its keys"],
)
async def test_a_card_that_is_cut_is_left_to_the_pane(tmp_path, cut) -> None:
    assert cut != CARD
    assert await Agy(tmp_path, cut).call(COMMAND).left_to_the_pane()


@pytest.mark.parametrize(
    "name",
    [
        "\x1b[1mRequesting",
        "finished-with-the-copy\n\n",
        "  2. Yes",
        "commands that start with 'cp' (",
        "'cp' (",
        "cp' (",
    ],
)
async def test_a_card_that_the_pane_shows_the_end_of_is_still_there(tmp_path, name) -> None:
    """The pane was made smaller. The card is the one that the owner was shown, and the buttons
    wait for it."""
    agy = Agy(tmp_path).call(COMMAND, a_call("run_command", CommandLine="git push"))
    ask = await agy.ask()
    agy.pane.before = CARD[CARD.rindex(name) :]
    assert out_of_sight(await agy.ask(), ask)
    rule = ask_rule(agy.agent)
    assert await rule.answer(agy.pane.session_id, ask, ONCE) is AskOutcome.UNREACHABLE
    agy.pane.before = CARD
    assert await rule.answer(agy.pane.session_id, ask, ONCE) is AskOutcome.ANSWERED


@pytest.mark.parametrize("name", ["(Persist", "settings.json)", "  4. No, cancel"])
async def test_a_card_whose_last_rows_alone_are_on_the_pane_is_still_there(tmp_path, name) -> None:
    """They hold no word of its command, and the agent runs no other call while it stands."""
    agy = Agy(tmp_path).call(COMMAND)
    ask = await agy.ask()
    agy.pane.before = CARD[CARD.rindex(name) :]

    assert await ask_rule(agy.agent).answer(agy.pane.session_id, ask, ONCE) is (
        AskOutcome.UNREACHABLE
    )
    assert agy.pane.keys == []


async def test_a_card_whose_answers_quote_another_command_is_another_request(
    tmp_path,
) -> None:
    agy = Agy(tmp_path).call(COMMAND)
    ask = await agy.ask()
    agy.pane.before = drawn("command_card_long")

    assert await agy.left_to_the_pane()
    assert await ask_rule(agy.agent).answer(agy.pane.session_id, ask, ONCE) is AskOutcome.GONE


async def test_a_card_that_quotes_a_cut_command_is_still_there(tmp_path) -> None:
    """Its last lasting answer quotes the command as far as it fits, and three dots."""
    lines = ["cat << 'EOF' > lines.txt", *(str(number) for number in range(1, 41)), "EOF"]
    agy = Agy(tmp_path, a_card(*lines)).runs("\n".join(lines), "git push")
    ask = await agy.ask()
    assert ask.resources == ("\n".join(lines),)
    agy.pane.before = drawn("command_card_long")

    assert out_of_sight(await agy.ask(), ask)


async def test_a_taller_card_that_took_its_place_is_another_request(tmp_path) -> None:
    lines = "\n".join(str(number) for number in range(1, 41))
    agy = Agy(tmp_path).call(COMMAND)
    ask = await agy.ask()
    agy.runs(f"cat << 'EOF' > lines.txt\n{lines}\nEOF").pane.before = drawn("command_card_long")

    assert await ask_rule(agy.agent).answer(agy.pane.session_id, ask, ONCE) is AskOutcome.GONE


async def test_the_saved_card_taller_than_the_pane_is_left_to_it(tmp_path) -> None:
    lines = "\n".join(str(number) for number in range(1, 41))
    agy = Agy(tmp_path, drawn("command_card_long")).runs(f"cat << 'EOF' > lines.txt\n{lines}\nEOF")
    assert await agy.left_to_the_pane()


@pytest.mark.parametrize(
    "options",
    [
        _OPTIONS.replace("Yes, run command", "Yes, run every command"),
        _OPTIONS.replace("No, cancel", "No, and stop asking"),
        _OPTIONS.replace("> 1. Yes, run command\n", "> 1. Maybe\n"),
        _OPTIONS.replace("  2. Yes, and always allow in", "  2. No, and never allow in"),
        _OPTIONS.replace("  4. No, cancel", "  5. No, cancel"),
        _OPTIONS.replace("  4. No, cancel", "  4. No, cancel\n  5. Something else"),
        _OPTIONS.replace("  4. No, cancel", "  4. No, and always deny it\n  5. No, cancel"),
        _OPTIONS.replace("  4. No, cancel", "  4. No, cancel\n  5. Yes, and always allow it"),
        _OPTIONS.replace("  4. No, cancel", "  4. No, cancel\n  5. No, cancel"),
        _OPTIONS.replace("Yes, run command\n", "Yes, run command\nand all that follow\n"),
        _OPTIONS.replace("start with 'cp'\n", "start with 'cp\n  4. No, cancel'\n", 1),
        _OPTIONS.replace("start with 'cp'\n", "start with 'cp\n  3. Yes, run command'\n", 1),
    ],
    ids=[
        "a yes",
        "a no",
        "no yes",
        "a lasting no",
        "a gap",
        "one more",
        "a lasting no before",
        "a lasting yes after",
        "two that cancel",
        "a longer yes",
        "no twice",
        "yes twice",
    ],
)
async def test_other_answers_are_another_question(tmp_path, options) -> None:
    assert options != _OPTIONS
    agy = Agy(tmp_path, CARD.replace(_OPTIONS, options)).call(COMMAND)
    assert await agy.left_to_the_pane()


@pytest.mark.parametrize(("answer", "key"), [(ONCE, "1"), (REJECT, "4")])
async def test_a_card_that_also_offers_lasting_refusals_is_answered(tmp_path, answer, key) -> None:
    """It does once a command that starts alike was refused."""
    command = "cp /dev/null allowed.txt"
    card = pane("command_card_refused_before_80_styled")
    assert "  6. No, and always deny for commands" in card
    agy = Agy(tmp_path, card, pane("command_card_declined")).runs(command)
    ask = await agy.ask()
    assert ask.resources == (command,)

    assert await agy.press(ask, answer) is AskDelivery.TAKEN
    assert agy.pane.keys == [key]

    low = Agy(tmp_path / "low", card).runs(command)
    ask = await low.ask()
    low.pane.before = card[card.index("  5. No, and") :]
    assert out_of_sight(await low.ask(), ask)


async def test_the_digit_is_the_one_beside_the_answer(tmp_path) -> None:
    two = "> 1. Yes, run command\n  2. No, cancel"
    agy = Agy(tmp_path, CARD.replace(_OPTIONS, two), pane("command_card_declined")).call(COMMAND)

    assert await agy.press(await agy.ask(), REJECT) is AskDelivery.TAKEN
    assert agy.pane.keys == ["2"]


async def test_a_lasting_answer_is_never_given(tmp_path) -> None:
    agy = Agy(tmp_path).call(COMMAND)
    assert await agy.press(await agy.ask(), ALWAYS) is AskDelivery.NOT_SENT
    assert agy.pane.keys == []


@pytest.mark.parametrize(
    ("name", "call"),
    [
        ("edit_card", an_edit("hello.txt")),
        ("create_card", an_edit("new-file.txt")),
        ("question_card", a_call("ask_question", questions=[{"question": "Tea or coffee?"}])),
        ("subagent_card", SUBAGENTS),
        ("dialog_trust", COMMAND),
    ],
)
async def test_no_other_question_is_answered(tmp_path, name, call) -> None:
    assert await Agy(tmp_path, pane(name)).call(call, COMMAND).left_to_the_pane()


async def test_an_empty_box_asks_nothing(tmp_path) -> None:
    assert await Agy(tmp_path, pane("idle")).call(COMMAND).ask() is None


async def test_a_command_that_draws_a_card_is_not_one(tmp_path) -> None:
    """Its rows are not bold, as the card's own are. The whole command is shown, or nothing."""
    inner = [
        "true",
        "Command",
        "─" * 100,
        "Run this command?",
        "> 1. Yes, run command",
        "  2. No, cancel",
        "Requesting permission for:",
        "ls",
    ]
    command = "\n".join(inner)
    agy = Agy(tmp_path, a_card(*inner)).runs("ls")
    assert await agy.left_to_the_pane()

    assert (await agy.runs(command).ask()).resources == (command,)


@pytest.mark.parametrize("command", ["echo " + "a b " * 400, "cp a\u3164b c", "cp \u05d0 \u05d1"])
async def test_a_command_that_cannot_be_shown_whole_is_not_answered(tmp_path, command) -> None:
    rows, left = [], command.rstrip()
    while len(left) > 90:
        end = left.rindex(" ", 0, 95)
        rows, left = [*rows, left[:end]], left[end + 1 :]
    agy = Agy(tmp_path, a_card(*rows, left)).runs(command)
    ask = await agy.ask()

    assert shown_whole(ask) is None
    outcome = await ask_rule(agy.agent).answer(agy.pane.session_id, ask, ONCE)
    assert outcome is AskOutcome.REFUSED and agy.pane.keys == []


async def test_a_command_too_long_to_note_is_left_to_the_pane(tmp_path) -> None:
    word = "x" * MAXIMUM_COMMAND_CHARACTERS
    kept, longer = f"{word[:-5]}", f"{word}y"
    for command, left in ((kept, False), (longer, True)):
        rows = [command[at : at + 100] for at in range(0, len(command), 100)]
        agy = Agy(tmp_path / str(left), a_card(*rows)).runs(command)
        assert ((await agy.ask()).resources == ()) is left


_A_LONG_FILE = "cat > notes.md <<'EOF'\n" + "a line of the notes\n" * 150 + "EOF"


@pytest.mark.parametrize("card", [("rm -rf build",), ("cp a.txt b.txt &&", "rm a.txt")])
async def test_a_call_too_long_to_note_leaves_a_shorter_card_its_buttons(tmp_path, card) -> None:
    """A long file written by the same step, or by a helper earlier in the turn, which stands until
    the turn ends."""
    command = "\n".join(card)
    own = a_call("run_command", CommandLine=_A_LONG_FILE)
    helper = own | {"conversationId": "a-helper"}
    asked = a_call("run_command", CommandLine=command)
    for place, calls in (
        ("own", (own, asked)),
        ("after", (asked, own)),
        ("helper", (helper, asked)),
    ):
        agy = Agy(tmp_path / place, a_card(*card)).call(*calls)
        assert (await agy.ask()).resources == (command,), place
        assert {note.command for note in agy.notes} == {command, None}


@pytest.mark.parametrize(
    ("card", "longer"),
    [
        ("go test ./...", "go test ./" + " " * 2000 + "&& rm -r x"),
        ("rm -r x", "x" * 2000 + "\x1b[2K\x1b[1Grm -r x"),
        ("rm -r x", "\u200b" * 2000 + "rm -r x"),
    ],
    ids=["cut", "drawn over", "nothing drawn"],
)
async def test_a_call_too_long_to_note_that_may_be_the_card_leaves_it_to_the_pane(
    tmp_path, card, longer
) -> None:
    agy = Agy(tmp_path, a_card(card)).runs(card, longer)
    assert await agy.left_to_the_pane()


async def test_no_key_goes_onto_another_card(tmp_path) -> None:
    agy = Agy(tmp_path).call(COMMAND)
    ask = await agy.ask()
    agy.pane.before = a_card("rm -r c")
    agy.runs("rm -r c")

    assert await agy.press(ask) is AskDelivery.NOT_SENT
    assert await ask_rule(agy.agent).answer(agy.pane.session_id, ask, ONCE) is AskOutcome.GONE
    assert agy.pane.keys == []


@pytest.mark.parametrize(
    "stands",
    [
        pane("edit_card"),
        pane("question_card"),
        pane("subagent_card"),
        a_card("rm -r c", "..."),
        a_card("rm -r c"),
        CARD.replace(_OPTIONS, "> 1. Yes, run command\n  2. No, and stop asking"),
    ],
    ids=["an edit", "a question", "a subagent", "cut", "not noted", "other answers"],
)
async def test_an_ask_that_another_card_replaced_is_no_longer_waiting(tmp_path, stands) -> None:
    """The card that stands is one the bot cannot answer. The agent was read all the same."""
    agy = Agy(tmp_path).call(COMMAND)
    ask = await agy.ask()
    agy.pane.before = stands

    assert await agy.left_to_the_pane() and not await agy.unknown()
    assert await ask_rule(agy.agent).answer(agy.pane.session_id, ask, ONCE) is AskOutcome.GONE
    assert agy.pane.keys == []


async def test_a_card_that_may_be_another_s_by_the_time_of_the_key_gets_none(tmp_path) -> None:
    looks = 0

    def told(_shown: InterruptPane) -> None:
        nonlocal looks
        looks += 1
        if looks == 3:
            agy.runs(COPY.replace("echo finished", "echo\nfinished"))

    agy = Agy(tmp_path, on_capture=told).call(COMMAND)
    ask = await agy.ask()
    looks = 1

    assert await agy.press(ask) is AskDelivery.NOT_SENT
    assert agy.pane.keys == []


async def test_a_card_that_the_owner_types_into_is_still_there(tmp_path) -> None:
    agy = Agy(tmp_path, pane("command_card_amend_80_styled")).runs(WRAPPED)
    assert await agy.unknown()


async def test_a_card_that_changes_under_the_key_gets_none(tmp_path) -> None:
    """Another one is drawn between the last look and the key."""
    looks = 0

    def change(shown: InterruptPane) -> None:
        nonlocal looks
        looks += 1
        if looks == 3:
            shown.before = a_card("rm -r c")

    agy = Agy(tmp_path, on_capture=change).call(COMMAND).runs("rm -r c")
    ask = await agy.ask()
    looks = 1

    assert await agy.press(ask) is AskDelivery.NOT_SENT
    assert agy.pane.keys == []


async def test_the_same_command_asked_again_is_another_request(tmp_path) -> None:
    agy = Agy(tmp_path).call(COMMAND)
    first = await agy.ask()
    agy.call(_model_call(1), COMMAND)
    second = await agy.ask()

    assert first.resources == second.resources and first != second
    assert await agy.press(first) is AskDelivery.NOT_SENT
    assert await agy.press(second) is AskDelivery.TAKEN
    assert agy.pane.keys == ["1"]


async def test_the_same_command_twice_in_one_step_is_left_to_the_pane(tmp_path) -> None:
    """Nothing tells the second card from the first, which the owner may have answered there."""
    agy = Agy(tmp_path).call(COMMAND, COMMAND)
    ask = await agy.ask()
    assert ask.resources == ()
    assert await agy.press(ask) is AskDelivery.NOT_SENT and agy.pane.keys == []


@pytest.mark.parametrize("ids", [ANOTHER, {"conversationId": "a-helper"}])
async def test_another_agents_call_with_the_same_words_does_not_replace_the_request(
    tmp_path, ids
) -> None:
    """Before the call that asks, or while its card stands."""
    agy = Agy(tmp_path).call(_model_call(0)).call(COMMAND | ids, nested=ids is ANOTHER)
    ask = await agy.call(COMMAND).ask()
    agy.call(COMMAND | ids, nested=ids is ANOTHER)

    assert [note.aside for note in agy.notes] == [True, False, True]
    assert await agy.ask() == ask and ask.resources == (COPY,)
    assert await agy.press(ask) is AskDelivery.TAKEN


async def test_a_card_that_stays_is_not_confirmed(tmp_path) -> None:
    agy = Agy(tmp_path, CARD, CARD).call(COMMAND)

    assert await agy.press(await agy.ask()) is AskDelivery.UNCONFIRMED
    assert agy.pane.keys == ["1"], "sent once"


@pytest.mark.parametrize(
    "after",
    [
        CARD[CARD.rindex("Run this command?") :],
        "$ \n",
        "\n",
        CARD.replace("tab Amend", "") + "\n ┃ x needs approval for y\n",
    ],
)
async def test_a_pane_that_no_longer_shows_what_came_of_it_confirms_nothing(
    tmp_path, after
) -> None:
    """Made smaller under the card, say, or a program that ended."""
    agy = Agy(tmp_path, CARD, after).call(COMMAND)
    assert await agy.press(await agy.ask()) is AskDelivery.UNCONFIRMED


async def test_a_digit_that_moved_is_not_pressed(tmp_path) -> None:
    """The same command, asked with other answers between the last look and the key."""
    looks = 0

    def change(shown: InterruptPane) -> None:
        nonlocal looks
        looks += 1
        if looks == 3:
            shown.before = CARD.replace(_OPTIONS, "> 1. Yes, run command\n  2. No, cancel")

    agy = Agy(tmp_path, on_capture=change).call(COMMAND)
    ask = await agy.ask()
    looks = 1

    assert await agy.press(ask, REJECT) is AskDelivery.NOT_SENT
    assert agy.pane.keys == []


async def test_an_answer_names_the_request_it_is_for(tmp_path) -> None:
    agy = Agy(tmp_path).call(COMMAND)
    ask = await agy.ask()
    said = await agy.agent.answer_permission(agy.pane.session_id, "another", ONCE, expected=ask)
    assert said is AskDelivery.NOT_SENT and agy.pane.keys == []


@pytest.mark.parametrize("next_card", [a_card("rm -r c"), pane("edit_card")])
async def test_the_next_question_says_that_this_one_was_taken(tmp_path, next_card) -> None:
    agy = Agy(tmp_path, CARD, next_card).call(COMMAND)
    assert await agy.press(await agy.ask()) is AskDelivery.TAKEN


async def test_a_pane_that_is_not_antigravitys_is_not_read(tmp_path) -> None:
    agy = Agy(tmp_path, "$ \n").call(COMMAND)
    assert await agy.unknown()
