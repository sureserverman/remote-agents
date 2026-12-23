"""How Pi draws its prompt box, its work and its questions.

Measured on 0.85.1 at 100 and 50 columns (`docs/acceptance-pi-screens.md`); the captures are in
`tests/fixtures/panes/pi/`.
"""

from __future__ import annotations

from remote_agents.ports.provider_descriptor import ComposerScreen, TrustDialog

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
)

#: The box is what stands between two rules. The upper one may carry the work in progress and how
#: much of a tall draft is out of sight, `── ⠧ Working ─── ↑ 3 more ───`; the lower one, how much
#: is below. Two plain rules are as wide as each other, which a shorter line the owner typed is not.
_PLAIN = r"─{10,}"
_ABOVE = r"─+ ↑ \d+ more ─+"
_BELOW = r"─+ ↓ \d+ more ─+"
_WORKING = r"── (?!↑ \d)[^\n]* ─+"
_LOWER = rf"(?:(?(rule)(?P=rule)|{_PLAIN})|{_BELOW})"
#: The list a typed `/` opens stands below the box.
_LIST = r"(?:\n(?:→ |  )[^\n]*)*"
#: Then the folder, the figures, and what an extension may add under them.
_FOOTER = r"\n[~/][^\n]*\n[^\n]*(?:%/|\?/|\.\.\.)[^\n]*(?:\n[^\n]*){0,3}"
_BOX = (
    rf"^(?:(?P<rule>{_PLAIN})\n|{_WORKING}\n|(?={_ABOVE}\n))"
    rf"(?P<draft>(?:{_ABOVE}\n)?(?:(?!{_LOWER}$|{_WORKING}$)[^\n]*\n)*?)"
    rf"{_LOWER}{_LIST}{_FOOTER}\Z"
)

#: From a picker's own line down to the rule under it, and the end of the screen. The trust
#: question at the start has no footer yet.
_REST = rf"[^\n]*(?:\n(?!─)[^\n]*)*\n{_PLAIN}(?:{_FOOTER})?\Z"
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

PI_COMPOSER = ComposerScreen(
    composer=_BOX,
    # `Working` is gone while Pi waits to try the model again and while it compacts, so the row it
    # draws above the box for those counts too, and for a shell command of the owner's.
    busy=(
        rf"{_WORKING}\n(?:(?!{_PLAIN}$)[^\n]*\n)*(?:{_PLAIN}|{_BELOW}){_LIST}{_FOOTER}\Z",
        rf"^ \S [^\n]*\((?:escape|escape/ctrl\+c) to cancel\)\n(?:─[^\n]*\n)+?"
        rf"(?:(?!─)[^\n]*\n)*(?:{_PLAIN}|{_BELOW}){_LIST}{_FOOTER}\Z",
    ),
    dialogs=tuple(picker + _REST for picker in _PICKERS),
    folded=(r"\[paste #\d+ (?:\+\d+ lines|\d+ chars)\]",),
    scrolled=rf"^{_ABOVE}$",
    # A pasted command opens no list, and `Enter` runs what was pasted: so it is pressed only where
    # no list is drawn, that is where the folder stands right under the box.
    menu_absent=rf"(?:\A|\n)(?:{_PLAIN}|{_BELOW}) *\n[~/][^\n]*\n[^\n]*(?:%/|\?/|\.\.\.)[^\n]*"
    r"(?:\n[^\n]*)*\Z",
    pasted_command_opens_no_menu=True,
    draft_line=r"^\s*",
)
