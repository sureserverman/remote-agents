"""How Pi draws its prompt box, its work and its questions.

Measured on 0.85.1 at 100 and 50 columns (`docs/acceptance-pi-screens.md`); the captures are in
`tests/fixtures/panes/pi/`.
"""

from __future__ import annotations

from remote_agents.ports.provider_descriptor import ComposerScreen, TrustDialog
from remote_agents.ports.screen_check import ScreenCheck
from remote_agents.ports.turn_interrupt import InterruptKey

#: Asked before anything else is drawn. The mark opens on `Trust`, which Pi saves for this folder.
#: `Escape` is the "no" that saves nothing; Pi then stays open, and the pane is ended for it.
PI_TRUST_DIALOG = TrustDialog(
    question="Trust project folder?",
    affirmative="Trust",
    negative="Do not trust",
    cursor="→",
    identifies_by="This allows pi to load",
    answer_keys=("Enter", "Escape"),
    whole_rows=True,
    last_row=r"─+",
)

#: The box is what stands between two rules. The upper one may carry the work in progress and how
#: much of a tall draft is out of sight, `── ⠧ Working ─── ↑ 3 more ───`; the lower one, how much
#: is below. Two plain rules are as wide as each other, which a shorter line the owner typed is not.
#: What is out of sight counts as a part of the draft: the rows drawn may all be blank.
_PLAIN = r"─{10,}"
_ABOVE = r"─+ ↑ \d+ more ─+"
_BELOW = r"─+ ↓ \d+ more ─+"
_WORKING = r"── (?!↑ \d)[^\n]* ─+"
_LOWER = rf"(?(rule)(?P=rule)|{_PLAIN})"
#: Under the box, the list a typed `/` opens, or up to a dozen rows an extension keeps there. Their
#: first column is blank and the next is not, which no row of the list is.
_LIST = r"(?:\n(?:→ |  )[^\n]*)*"
_KEPT_UNDER = r"(?:\n [^ \n][^\n]*){0,12}"
#: Then the folder, the figures, and what an extension may add under them.
_FOOTER = r"\n[~/][^\n]*\n[^\n]*(?:%/|\?/|\.\.\.)[^\n]*(?:\n[^\n]*){0,3}"
_FOOTER_ROWS = _FOOTER.removesuffix("{0,3}") + r"*\Z"
_END = rf"{_LIST}{_KEPT_UNDER}{_FOOTER}\Z"
_BOX = (
    rf"^(?:(?P<rule>{_PLAIN})\n|{_WORKING}\n|(?={_ABOVE}\n))"
    rf"(?P<draft>(?:{_ABOVE}\n)?(?:(?!(?:{_LOWER}|{_BELOW}|{_WORKING})$)[^\n]*\n)*?"
    rf"(?:{_BELOW}|(?={_LOWER}$)))(?:{_LOWER})?{_END}"
)
#: `Working` is gone while Pi waits to try the model again and while it compacts. A row above the
#: box says so instead, as one does for a shell command of the owner's:
#: ` ⠼ Retrying (1/3) in 3s... (escape to cancel)`. It wraps under about 46 columns. A command
#: draws a rule of its own next, and an extension may keep rows between that and the box. A dozen
#: rows are allowed for, about what Pi gives one extension: with more, a row that an answer quoted
#: long ago would count.
_STATUS = (
    r"^ [\u2800-\u28ff] [^\n]*(?:\n [^\n]*)?cancel\)\n"
    r"(?:─[^\n]*\n)?(?:(?!─)[^\n]*\n){0,12}?─[^\n]*\n"
)

#: From a picker's own line down to the rule under it, and the end of the screen. The trust
#: question at the start has no footer yet.
_REST = rf"[^\n]*(?:\n(?!─)[^\n]*)*\n{_PLAIN}(?:{_KEPT_UNDER}{_FOOTER})?\Z"
_PICKERS = (
    r"^ ↑↓ navigate  enter (?:select|save)",  # /login, /trust, the trust question, an extension's
    r"^ enter submit  escape/ctrl\+c cancel",  # an extension's line of text
    r"(?:^|· )Escape/Ctrl\+C to cancel",  # /model, /thinking
    r"^  Type to search · Enter/Space to change",  # /settings
    r"^  Enter toggle · Ctrl\+A all",  # /scoped-models
    r"(?:^|^Resume Session [^\n]*  )[◉○] Current Folder \| ",  # /resume
    r"^  Message \d+ of \d+$",  # /fork
    rf"^  Type to search:[^\n]*\n{_PLAIN}",  # /tree
)

#: The box's lower edge, as one row.
BOX_END = rf"(?:{_PLAIN}|{_BELOW})"

_BUSY_ROW = rf"{_STATUS}(?:(?!─)[^\n]*\n)*(?:{_PLAIN}|{_BELOW}){_END}"
#: Pi's own wait: for its next try, or while it shortens the conversation by itself. A command of
#: the owner's draws the same kind of row, and `Escape` there ends the turn running beside it.
_WAITING = (
    rf"(?=^ [\u2800-\u28ff] [^\n]*(?:\n [^\n]*)?(?:Retrying \(|Auto-compacting\.)){_BUSY_ROW}"
)

#: The list a typed `/` opens, with a row in it. `Escape` closes that and not the turn.
_LIST_OPEN = rf"^(?:{_PLAIN}|{_BELOW})(?:\n(?:→ |  )[^\n]*)+{_KEPT_UNDER}{_FOOTER}\Z"

PI_COMPOSER = ComposerScreen(
    composer=_BOX,
    busy=(
        rf"{_WORKING}\n(?:(?!{_PLAIN}$)[^\n]*\n)*(?:{_PLAIN}|{_BELOW}){_END}",
        _BUSY_ROW,
    ),
    dialogs=tuple(picker + _REST for picker in _PICKERS),
    folded=(r"\[paste #\d+ (?:\+\d+ lines|\d+ chars)\]",),
    scrolled=rf"^(?:{_ABOVE}|{_BELOW})$",
    # A pasted command opens no list, and `Enter` runs what was pasted: so it is pressed only where
    # no row of a list is drawn under the box.
    menu_absent=rf"(?:\A|\n)(?:{_PLAIN}|{_BELOW}) *{_KEPT_UNDER}{_FOOTER_ROWS}",
    pasted_command_opens_no_menu=True,
    busy_outside_a_turn=True,
    draft_line=r"^\s*",
)

#: One `Escape`. A draft stays, and messages waiting in Pi go back to the box. A second within half
#: a second on an empty box opens `/tree`. In a wait it cancels the wait: the turn's outcome came
#: before it, and Pi may go on with a message queued behind it.
PI_INTERRUPT = InterruptKey(
    "Escape",
    keeps_draft=True,
    cut_off=r"^ (?:Operation aborted|Error: This operation was aborted) *$",
    waits=(_WAITING,),
    closes=(_LIST_OPEN,),
)

#: The check of a new version, in a throwaway home. Pi opens on its box with no login. Told to be
#: offline, it asks the network for no update and draws no notice of one. No shell step: nothing
#: here types a `!` line into Pi.
#: `--no-approve` keeps the trust question away. Pi asks it under any folder that holds
#: `.agents/skills`, its own home apart, and the owner's real home is one above the throwaway one.
PI_SCREEN_CHECK = ScreenCheck(environment={"PI_OFFLINE": "1"}, arguments=("--no-approve",))
