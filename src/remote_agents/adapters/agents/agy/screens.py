"""How Antigravity draws its prompt box, its work and its questions.

Measured on 1.6.3 at 100 and 50 columns, and a few screens narrower or shorter
(`docs/acceptance-agy-screens.md`, `docs/acceptance-agy-permissions.md`); the captures are in
`tests/fixtures/panes/agy/`.
"""

from __future__ import annotations

import re

from remote_agents.ports.provider_descriptor import ComposerScreen, DraftPaging, TrustDialog
from remote_agents.ports.turn_interrupt import InterruptKey

#: Asked before anything else is drawn, in a folder Antigravity does not know. Its rows start at the
#: left edge; an answer that shows them is indented, so the line break is a part of the mark.
AGY_TRUST_DIALOG = TrustDialog(
    question="Do you trust the contents of this project?",
    affirmative="Yes, I trust this folder",
    negative="No, exit",
    cursor=">",
    identifies_by="\nAntigravity CLI requires",
    # Its keys, the model's row, and room for a notice. The further rows of a card's command start
    # at the left edge as well, but the card's own answers and keys are under them.
    last_row=r" +↑/↓ (?i:Navigate)(?: · |\n +)enter (?i:Confirm)[^\n]*"
    r"(?:\n(?![─>!]|esc to cancel|\? for|Keyboard:| *(?:↑/↓|←/→))[^\n]*){0,3}",
)

#: A row of keys is matched in either case: 1.6.4 wrote `Navigate`, 1.6.7 writes `navigate`.
_RULE = r"─{10,}"
#: The box's lower rule carries the context mark, which the launch asks for. No other line does.
_LOWER = r"─+ ctx \d+% ─+"
#: Between it and the last row stand the panel of what runs in the background, the command list, or
#: nothing. Any other row there is a page that has the keys, over a box that is still drawn empty.
_BACKGROUND = rf"  ● [^\n]*\n(?:  [^\n]*\n)*{_RULE} *\n"
_COMMANDS = r"(?:[^\n]*\n){1,8}  ↑/↓ (?i:Navigate · enter Select) · tab[^\n]*\n"
_UNDER = rf"\n(?:{_BACKGROUND}|{_COMMANDS})?[^\n]*\Z"
_MARK_AND_DRAFT = r"[^\n]*(?:\n  [^\n]*)*"

#: What the empty box holds in the modes that Shift+Tab cycles through (1.6.4; Auto 1.6.7), cut in
#: a narrow pane.
_HINTS = (
    "Auto mode: edits & safe commands auto-approved (shift+tab to cycle)",
    "Accept-edits mode: file edits auto-approved (shift+tab to cycle)",
    "Plan mode: research & plan only (shift+tab to cycle)",
)


def _hint(whole: str) -> str:
    named = whole.index(":") + 1
    cut = "|".join(re.escape(whole[:end]) for end in range(named, len(whole)))
    return rf"{re.escape(whole)}|(?:{cut})\.\.\."


#: The box at the bottom of the pane, whatever is in it, with the figure of its context mark.
#: Read with the spaces at the end of each row gone, so an empty row of a draft has none.
MARKED_BOX = rf"^{_RULE}\n[>!][^\n]*(?:\n(?:  [^\n]*)?)*\n─+ ctx (?P<percent>\d+)% ─+{_UNDER}"

AGY_COMPOSER = ComposerScreen(
    # `!` in place of `>` is shell mode. It is left in the draft, so an empty one is not idle.
    composer=(rf"^{_RULE}\n(?:>|(?=!))(?P<draft>{_MARK_AND_DRAFT})\n{_LOWER}{_UNDER}"),
    placeholders=tuple(_hint(whole) for whole in _HINTS),
    shell=rf"^{_RULE}\n!{_MARK_AND_DRAFT}\n{_LOWER}{_UNDER}",
    busy=(
        # The words beside the spinner are the model's own. A tip, queued messages and a news band
        # may stand between it and the box.
        rf"^[\u2800-\u28ff] [^\n]*\n(?:(?!─)[^\n]*\n){{0,20}}?{_RULE}\n"
        rf"[>!]{_MARK_AND_DRAFT}\n{_LOWER}{_UNDER}",
        # Directly under the box: the command list has the same words, with rows in between.
        rf"^{_LOWER}\n(?:{_BACKGROUND})?esc to cancel[^\n]*\Z",
        # 1.6.4 wrote `Press up`, 1.6.7 writes `press ↑`.
        r"^  (?:Press up|press ↑) to edit queued messages[^\n]*\Z",
    ),
    # Every card, list and page ends in its keys, and then the last row. The command list does too,
    # but its keys are for the draft in the box.
    dialogs=(
        r"^ {2,3}↑/↓ (?i:Scroll|Navigate(?! · enter Select · tab))[^\n]*(?:\n[^\n]*){0,3}\Z",
        r"^ {2,3}←/→ switch view[^\n]*(?:\n[^\n]*){0,3}\Z",
        r"^Keyboard: [^\n]*(?:\n[^\n]*){0,3}\Z",
        # The command card after `Tab`, while the owner types what to do next into it (1.6.4).
        r"^  enter (?i:Submit) *(?:\n[^\n]*){0,3}\Z",
    ),
    folded=(r"\[Pasted text #\d+ (?:\+\d+ lines|\d+ chars)\]",),
    # On the mark's own row, over the end of a draft the pane has no room for.
    scrolled=r"^ ↑ (?P<rows>\d+) more lines?$",
    draft_paging=DraftPaging("C-Home", "C-End", "Down", below=r"↓ (?P<rows>\d+) more lines?"),
    command_menu=rf"^{_LOWER}\n> (?P<first>/\S+)",
    space_closes_file_list=True,
    # A row of the list starts at most three columns in, and the model's name on the last row far
    # beyond.
    menu_absent=rf"\n{_LOWER} *\n(?:{_BACKGROUND})?(?: *\n)* {{4,}}\S[^\n]*\s*\Z",
    # Still drawn after 8 seconds, so it is no dialog: a message or a second Stop may follow it.
    exit_confirm=r"^press ctrl\+d again to exit[^\n]*\s*\Z",
    exit_ends_turn=True,
)

#: One `Escape`. A draft stays, and a queued message goes back into the box. No event follows, so
#: the line directly above the box is what confirms it, cut at the pane's width.
AGY_INTERRUPT = InterruptKey(
    "Escape",
    keeps_draft=True,
    hook_tells=False,
    cut_off=rf"^  ⎿  Interrupted · [^\n]*\n{_RULE}\n[>!]",
    closes=(
        # An open list of commands or files takes the key, and the turn runs on.
        rf"^{_LOWER}\n{_COMMANDS}[^\n]*\Z",
        # A subagent asks above the box while the main turn runs. Nor was that measured.
        rf"^ ?┃ [^\n]* needs approval for [^\n]*\n(?:(?: ?┃[^\n]*)? *\n)+{_RULE}\n[>!]",
        # In shell mode it was not measured.
        rf"^{_RULE}\n!{_MARK_AND_DRAFT}\n{_LOWER}{_UNDER}",
    ),
)
