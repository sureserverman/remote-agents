"""Grok's card is answered with its own row's digit, on the card that was shown (Task 2.4)."""

from __future__ import annotations

from pathlib import Path

import pytest
from interrupt_pane import FIXTURES, InterruptPane

from remote_agents.adapters.agents.cursor.ask_answer import GrokAskAnswers, command_card
from remote_agents.adapters.agents.registry import profile_composers
from remote_agents.adapters.tmux.composer import main_area
from remote_agents.ports.agent_activity import ActivityKind
from remote_agents.ports.agent_control import PermissionAnswer
from remote_agents.ports.ask_answer import AskDelivery, AskUnreadable

_GROK = FIXTURES / "grok_migration"
ONCE, REJECT, ALWAYS = PermissionAnswer.ONCE, PermissionAnswer.REJECT, PermissionAnswer.ALWAYS


def _screen(name: str) -> str:
    return (_GROK / f"{name}.txt").read_text(encoding="utf-8")


CARD = _screen("permission_card_command_100")
ALLOWED = _screen("permission_card_allowed_100")
REFUSED = _screen("permission_card_refused_100")
#: The next ask of the same turn replaces the card at once, with the same rows.
NEXT = CARD.replace("made.txt", "next.txt")
LONG = "cp /etc/hostname " + "averylongfilename_" * 14 + ".txt"

#: Every captured screen that shows a whole command card with the keys, and its command.
CARDS = {
    "permission_card_command_50": "cp /etc/hostname made.txt",
    "permission_card_command_100": "cp /etc/hostname made.txt",
    "permission_card_command_160": "cp /etc/hostname made.txt",
    "permission_card_command_183": "cp /etc/hostname p.txt",
    # A `·` of the command's own, at a row's end and at its break, beside Grok's mark for a space.
    "permission_card_always_100": "bash deploy·",
    "permission_card_dots_100": "cp " + "a" * 73 + " bbbb· cc·dd /tmp/x",
    "permission_card_marks_100": "cp " + "a" * 70 + " ··· b  ",
    "permission_card_url_100": "curl https://a.example/x·y· --data ·",
    "permission_card_lines_100": "cp /etc/hostname a.txt\ncp /etc/hostname b.txt\n\nrm c.txt",
    "permission_card_long_100": LONG,
    "permission_card_spaces_100": 'cp  /etc/hostname   "a  b.txt" ',
    "permission_card_wrapped_100": "cp /etc/hostname "
    + " ".join(f"file{number}.txt" for number in range(30)),
    "signed_in_permission_50": "echo drill > third-by-drill.txt",
    "signed_in_permission_100": "echo drill > third-by-drill.txt",
}


def test_every_captured_screen_is_read_as_its_card_or_as_none() -> None:
    grok = profile_composers()["cursor-agent"]
    read = {
        path.stem: card.command
        for path in _GROK.rglob("*.txt")
        if (card := command_card(main_area(path.read_text(encoding="utf-8"), grok))) is not None
    }
    assert read == CARDS


def test_only_an_underlined_dot_is_a_space() -> None:
    def card(row: str) -> str:
        return CARD.replace("cp /etc/hostname made.txt\n", row + "\n")

    for row, command in {
        "a\x1b[4m\x1b[38;5;179m·\x1b[0m": "a ",
        "a\x1b[4;1m··\x1b[24m": "a  ",
        # A colour's own `4` underlines nothing.
        "a\x1b[38;5;4m·\x1b[0m": "a·",
        "a\x1b[38;2;4;4;4m·": "a·",
        "a\x1b[4m\x1b[m·": "a·",
    }.items():
        assert command_card(card(row)).command == command, repr(row)
    assert command_card(card("a \x1b[4m·\x1b[0m b")) is None, "a mark where Grok draws none"
    assert command_card(card("a\ue000")) is None, "this module's own stand-in"
    link = "\x1b]8;;https://a.example\x1b\\cp x\x1b]8;;\x1b\\"
    assert command_card(card(link)).command == "cp x"
    # Not padding: the shell reads it as part of the name, so it must reach the owner's check.
    assert command_card(card("rm x\u3000")).command == "rm x\u3000"


@pytest.mark.parametrize(
    "changed",
    (
        lambda card: card.replace("  ┃  2 (●) Yes, proceed\n", ""),
        lambda card: card.replace("Yes, proceed", "Yes, proceed and remember"),
        lambda card: card.replace("  ┃  4 (○) Never allow: cp /etc/hostname", "  ┃  4 (○) Maybe"),
        lambda card: card.replace("  ┃  3 (○) No", "  ┃  2 (○) No"),
        lambda card: card.replace("  ┃  2 (●) Yes", "  ┃    (●) Yes"),
        lambda card: card.replace("  ┃  ←/→ widen/narrow scope", "  ┃  … Ctrl+F to expand"),
        lambda card: card.replace("  ┃  ←/→ widen/narrow scope", "  ┃  something else"),
        lambda card: card.replace("  ┃  │ cp /etc/hostname made.txt\n", ""),
        lambda card: card.replace("2/4:select", "Tab:permission"),
        lambda card: card + "  ╭────╮\n  │ ❯  │\n  ╰────╯\n",
    ),
    ids=(
        "no yes",
        "a wider yes",
        "an unknown answer",
        "one digit twice",
        "a yes without a digit",
        "cut",
        "an unknown row",
        "no command",
        "the keys gone",
        "text above an input box",
    ),
)
def test_a_card_that_is_not_exactly_a_whole_command_card_is_none(changed) -> None:
    screen = changed(CARD)
    assert screen != CARD
    assert command_card(CARD) is not None and command_card(screen) is None


class _Grok:
    """Grok on one managed pane: what it last reported, and the terminal that reads and types."""

    def __init__(self, tmp_path: Path, before: str = CARD, after: str = ALLOWED, **more) -> None:
        self.pane = InterruptPane(tmp_path, "cursor-agent", before, after, **more)
        self.report: tuple[ActivityKind, int] | None = (ActivityKind.NEEDS_ANSWER, 7)
        self.agent = GrokAskAnswers(self.pane.terminal, self._newest, gone_within=0.4)

    async def _newest(self, session: str):
        assert session == str(self.pane.session_id)
        return self.report

    async def ask(self):
        return await self.agent.pending_permission(self.pane.session_id)

    async def press(self, ask, answer=ONCE) -> AskDelivery:
        return await self.agent.answer_permission(
            self.pane.session_id, ask.request_id, answer, expected=ask
        )


@pytest.mark.parametrize(
    ("answer", "after", "digit"),
    (
        (ONCE, ALLOWED, "2"),
        (ONCE, _screen("permission_card_running_100"), "2"),
        (REJECT, REFUSED, "3"),
        (ONCE, NEXT, "2"),
    ),
)
async def test_the_answers_own_digit_is_sent_once_and_the_screen_read_back(
    tmp_path, answer, after, digit
) -> None:
    grok = _Grok(tmp_path, after=after)
    ask = await grok.ask()
    assert ask.resources == ("cp /etc/hostname made.txt",)
    assert grok.pane.keys == [], "reading an ask presses nothing"
    assert await grok.press(ask, answer) is AskDelivery.TAKEN
    assert grok.pane.keys == [digit]


@pytest.mark.parametrize(("answer", "digit"), ((ONCE, "3"), (REJECT, "4")))
async def test_the_digit_is_read_from_the_row(tmp_path, answer, digit) -> None:
    """On this card `1` is a lasting rule and `2` is nothing."""
    grok = _Grok(tmp_path, _screen("permission_card_always_100"))
    assert await grok.press(await grok.ask(), answer) is AskDelivery.TAKEN
    assert grok.pane.keys == [digit]


async def test_a_card_that_stays_is_not_called_answered(tmp_path) -> None:
    grok = _Grok(tmp_path, after=CARD)
    assert await grok.press(await grok.ask()) is AskDelivery.UNCONFIRMED
    assert grok.pane.keys == ["2"], "and the key is not repeated"


#: Screens that show neither a whole command card nor Grok's input box.
UNREAD = {
    "blank": "",
    "cut": _screen("permission_card_collapsed_50"),
    "a file edit": _screen("permission_card_edit_100"),
    "answers wrapped": _screen("permission_card_command_34"),
    "keys gone": _screen("permission_card_unfocused_100"),
    "a reason being typed": _screen("permission_card_feedback_100"),
    "a rule being edited": _screen("permission_card_pattern_100"),
    "a character written out": _screen("permission_card_oddspace_100"),
    # One row without the sidebar's edge, so nothing beside the conversation is taken away.
    "sidebar kept": _screen("permission_card_command_183") + "x\n",
}


@pytest.mark.parametrize("after", UNREAD.values(), ids=UNREAD)
async def test_a_screen_nobody_can_read_after_the_key_confirms_nothing(tmp_path, after) -> None:
    grok = _Grok(tmp_path, after=after)
    assert await grok.press(await grok.ask()) is AskDelivery.UNCONFIRMED
    assert grok.pane.keys == ["2"]


@pytest.mark.parametrize(
    "report", (None, (ActivityKind.COMPLETED, 8), (ActivityKind.INTERRUPTED, 8))
)
async def test_a_card_on_the_screen_alone_is_no_ask_and_gets_no_key(tmp_path, report) -> None:
    grok = _Grok(tmp_path)
    ask = await grok.ask()
    grok.report = report
    assert await grok.ask() is None
    assert await grok.press(ask) is AskDelivery.NOT_SENT
    assert grok.pane.keys == []


@pytest.mark.parametrize(
    "now",
    [
        NEXT,
        ALLOWED,
        *(
            _screen(path.stem)
            for path in sorted(_GROK.glob("*.txt"))
            if CARDS.get(path.stem) != "cp /etc/hostname made.txt"
        ),
    ],
)
async def test_the_report_alone_sends_no_key_onto_any_other_screen(tmp_path, now) -> None:
    grok = _Grok(tmp_path)
    ask = await grok.ask()
    grok.pane.before = now
    assert await grok.press(ask) is AskDelivery.NOT_SENT
    assert grok.pane.keys == []


async def test_a_card_replaced_between_the_look_and_the_key_gets_no_key(tmp_path) -> None:
    """The screen is captured again under the key lock, and that capture is the one judged."""
    looks = []

    def replaced(pane) -> None:
        looks.append(1)
        if len(looks) == 3:  # the ask, the press's own look, then the one under the lock
            pane.before = NEXT

    grok = _Grok(tmp_path, on_capture=replaced)
    assert await grok.press(await grok.ask()) is AskDelivery.NOT_SENT
    assert len(looks) == 3 and grok.pane.keys == []


async def test_a_later_ask_with_the_same_command_is_another_ask(tmp_path) -> None:
    grok = _Grok(tmp_path)
    first = await grok.ask()
    grok.report = (ActivityKind.NEEDS_ANSWER, 9)
    later = await grok.ask()
    assert later.resources == first.resources and later.generation != first.generation
    assert await grok.press(first) is AskDelivery.NOT_SENT and grok.pane.keys == []


async def test_always_has_no_key(tmp_path) -> None:
    grok = _Grok(tmp_path)
    assert await grok.press(await grok.ask(), ALWAYS) is AskDelivery.NOT_SENT
    assert grok.pane.keys == []


async def test_an_unverified_pane_is_neither_read_nor_typed_into(tmp_path) -> None:
    ask = await _Grok(tmp_path).ask()
    grok = _Grok(tmp_path, verified=False)
    with pytest.raises(AskUnreadable):
        await grok.ask()
    assert await grok.press(ask) is AskDelivery.NOT_SENT
    assert grok.pane.keys == []


@pytest.mark.parametrize("name", [name for name in UNREAD if name != "a file edit"])
async def test_an_ask_that_cannot_be_read_is_not_called_gone(tmp_path, name) -> None:
    grok = _Grok(tmp_path, UNREAD[name])
    with pytest.raises(AskUnreadable):
        await grok.ask()


async def test_a_file_edit_that_replaced_the_card_is_no_ask_of_this_kind(tmp_path) -> None:
    """Read, and not for the bot to answer: the command's card is over."""
    edit = UNREAD["a file edit"]
    assert await _Grok(tmp_path, edit).ask() is None
    # A command names its own card, and is told by the rows it stands in.
    card = _screen("permission_card_command_100")
    titled = card.replace("›  Copy a file", "›  Allow Edit to w.txt?")
    titled = titled.replace("Yes, proceed", "Yes, go")
    assert titled.count("Allow Edit") == titled.count("Yes, go") == 1
    with pytest.raises(AskUnreadable):
        await _Grok(tmp_path, titled).ask()


async def test_a_screen_without_a_card_has_no_ask(tmp_path) -> None:
    assert await _Grok(tmp_path, ALLOWED).ask() is None
