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
from remote_agents.application.ask_answers import AskOutcome, shown_whole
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

    def call(self, *payloads: dict[str, object]) -> Agy:
        for payload in payloads:
            self._calls += 1
            spool_agent_event(
                io.BytesIO(json.dumps(payload).encode()),
                activity_directory=self._home,
                licence=lambda: hook_licence("agy"),
                hook_name="agy",
                environment={SESSION_ID_VARIABLE: str(self.pane.session_id)},
                now=lambda: START + timedelta(seconds=self._calls),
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
        return await self.unknown() or await self.ask() is None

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


async def test_a_card_that_does_not_show_the_whole_command_is_left_to_the_pane(tmp_path) -> None:
    """It ends in `...`, and so may the command of another call."""
    assert await Agy(tmp_path, a_card("echo a...")).runs("echo a...").left_to_the_pane()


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
            assert await agy.call(_model_call(number, **ids)).ask() == ask

    agy.call(_model_call(1))
    assert [note.aside for note in agy.notes] == [True], "a subagent's card may still stand"


ANOTHER = {"conversationId": "another", "rootConversationId": "another"}


async def test_another_agents_call_is_not_what_a_card_asks(tmp_path) -> None:
    agy = Agy(tmp_path).call(_model_call(0), COMMAND | ANOTHER)
    assert await agy.left_to_the_pane()


@pytest.mark.parametrize("later", [COMMAND | ANOTHER, _model_call(0, **ANOTHER)])
async def test_a_card_of_the_conversation_that_counts_as_another_is_not_an_older_call(
    tmp_path, later
) -> None:
    """After `/clear` the first conversation still counts as the session's own, and its last call
    stays noted. The new one asks for what its card draws alike: a line break where the width broke
    the row, and so a second command."""
    broken = COPY.replace("echo finished", "echo\nfinished")
    asks = a_call("run_command", CommandLine=broken) | ANOTHER
    agy = Agy(tmp_path).call(_model_call(0), COMMAND, _model_call(0, **ANOTHER), asks)

    assert [note.aside for note in agy.notes] == [False, True]
    assert await agy.unknown()
    assert await agy.call(later).unknown()


async def test_another_agents_call_that_may_be_drawn_like_this_one_leaves_it(tmp_path) -> None:
    agy = Agy(tmp_path).call(_model_call(0), COMMAND)
    assert await agy.ask() is not None
    assert await agy.call(a_call("run_command", CommandLine="\techo a") | ANOTHER).unknown()


@pytest.mark.parametrize(("ids", "kept"), [({}, CALLS_KEPT), (ANOTHER, ASIDE_CALLS_KEPT)])
async def test_more_calls_than_are_kept_leave_the_card_to_the_pane(tmp_path, ids, kept) -> None:
    others = [a_call("run_command", CommandLine=f"echo {number}") | ids for number in range(kept)]
    agy = Agy(tmp_path).call(_model_call(0), COMMAND, *others[: kept - 1 - (not ids)])
    assert await agy.ask() is not None
    assert await agy.call(others[-1]).unknown()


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


@pytest.mark.parametrize("name", ["\x1b[1mRequesting", "\x1b[1mRun this"])
async def test_a_card_that_the_pane_shows_the_end_of_is_still_there(tmp_path, name) -> None:
    """Made smaller, say. It may be the very card that the owner was shown."""
    assert await Agy(tmp_path, CARD[CARD.index(name) :]).call(COMMAND).unknown()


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
        "a longer yes",
        "no twice",
        "yes twice",
    ],
)
async def test_other_answers_are_another_question(tmp_path, options) -> None:
    assert options != _OPTIONS
    agy = Agy(tmp_path, CARD.replace(_OPTIONS, options)).call(COMMAND)
    assert await agy.left_to_the_pane()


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
        assert await agy.left_to_the_pane() is left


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

    assert await agy.ask() is None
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
    agy.call(COMMAND)
    second = await agy.ask()

    assert first.resources == second.resources and first != second
    assert await agy.press(first) is AskDelivery.NOT_SENT
    assert await agy.press(second) is AskDelivery.TAKEN
    assert agy.pane.keys == ["1"]


async def test_another_agents_call_does_not_replace_the_request(tmp_path) -> None:
    """A second `agy` that runs the same words while the card stands."""
    agy = Agy(tmp_path).call(saved("pre_invocation"), COMMAND)
    ask = await agy.ask()
    agy.call(COMMAND | {"conversationId": "another", "rootConversationId": "another"})

    assert [note.aside for note in agy.notes] == [False, True]
    assert await agy.ask() == ask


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
