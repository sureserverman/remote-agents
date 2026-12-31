"""How Grok Build 2.0.13 draws its screens, for a `cursor-agent` pane verified to run it.

The descriptor (`cursor/__init__.py`) declares these; a pane whose process is not Grok Build is
unverified and is read with none of them (`domain/cli_generation.py`, DEC-177).

Every pattern is backed by a capture under `tests/fixtures/grok_migration/`, at 100 and 50
columns: Stage 1 Task 1.1 (signed in and signed out) and the wrapped drafts and trust keys
measured on 2026-12-07 in a disposable, signed-out home.

- **Composer.** A rounded box at the bottom: `│ ❯ <draft>` and `│   <continuation>` rows,
  closed by `╰─ … <model> · <mode> ─╯`, then a hint line, a version line, and any
  status line the owner configured.
- **Busy.** `[stop]` at the end of the spinner row, and the `Ctrl+c:cancel` hint, which is
  drawn only while a turn runs (and on the permission card, which is a dialog first).
- **Dialogs.** The permission card (`N/M:select`; `Tab:permission`, `Enter:send` or
  `Enter:save` while its keys are elsewhere), the plan card (`a:approve`), the trust
  question, the sign-in chooser, the signed-out notice, and the exit notice the first
  `Ctrl+D` draws. Sign-in and signed-out are the owner's alone: nothing is typed there.
- **Trust.** The question alone is one other agents ask too; `Grok Build may run` is Grok's,
  and survives the 50-column wrap. No row is marked or movable; `y` trusts and `n` quits.
- **Sidebar.** At 140 columns and wider, the owner's sessions down the left, 39 columns closed
  by `│` on every row, with `+ New Agent` on its second (`wide_*_183.txt`, 2.0.25), and
  `[Hide]` after that since 2.0.31 (`wide_sidebar_183.txt`, 2026-12-31). The trust question is
  drawn without it.
- **Exit.** `Ctrl+D`, then `Ctrl+D` again while `Ctrl+d:press again to quit` is drawn (under a
  second), from an idle composer or into a running turn (measured on 2.0.25). Never over a draft,
  which is not measured.
"""

from __future__ import annotations

from remote_agents.ports.provider_descriptor import ComposerScreen, OwnerDialog, TrustDialog
from remote_agents.ports.screen_check import ScreenCheck

GROK_TRUST_DIALOG = TrustDialog(
    question="Do you trust the contents of this directory?",
    affirmative="Yes, proceed",
    negative="No, quit",
    cursor="",
    identifies_by="Grok Build may run",
    answer_keys=("y", "n"),
)

#: Up to a hint in Grok's own hint row: two columns in, after whole hints alone. A card's or a
#: thought's row starts there too, but with `┃`, and the box's with `│`; other text starts
#: further in.
_HINT_ROW = r"^  (?:[^ \n│┃]+:[^\n│┃]*│  )*"
_EXIT_NOTICE = _HINT_ROW + r"Ctrl\+d:press again to quit"
_SIGN_IN = OwnerDialog(r"Choose a sign-in method", "Grok Build's sign-in screen")
_SIGNED_OUT = OwnerDialog(r"^ *Signed out: /feedback works", "a signed-out Grok Build")

GROK_COMPOSER = ComposerScreen(
    composer=(
        r"^  │ ❯(?P<draft>[^\n]*(?:\n  │ [^\n]*)*?)\n"
        # Below the box: the hint and version lines, and a configured `[ui.status_line]`
        # with its own rows (four lines on the owner's pane, 2026-12-11). Claude's allows 12.
        r"  ╰[^\n]*╯(?:\n(?!  [╭│╰])[^\n]*){0,12}\Z"
    ),
    # The box's own border and margin, on the first row after `❯` and on every continuation.
    draft_line=r"^\s*│?\s*|\s*│$",
    # Typed and pasted text, a `/` command and an `@` file are not italic (2.0.25,
    # `suggestion_*_over_*.txt`, 2026-12-22).
    suggestion="italic",
    # A box shorter than its draft shows the draft's end and a bar: one row of it on an 80x24
    # welcome screen, eight in a conversation (2.0.25, `draft_scrolled_*.txt`).
    scrolled=r" █ │$",
    # Twelve lines pasted fold; three do not (`draft_folded_80.txt`).
    folded=(r"\[Pasted: \d+ lines\]",),
    side_panel=r"[ ▏]{2}\+ New Agent +(?:\[Hide\] +)?(?=│)",
    busy=(r"\[stop\]$", _HINT_ROW + r"Ctrl\+c:cancel"),
    dialogs=(
        r"^ *\d+/\d+:select",
        # The same card after an `Esc`, which gives its keys to the scrollback and answers nothing
        # (`permission_card_unfocused_100.txt`, 2.0.25, 2026-12-23).
        _HINT_ROW + r"Tab:permission",
        # And while a refusal's reason is typed on it (`permission_card_feedback_100.txt`).
        r"^  Enter:send  │  Esc:back",
        # And while its lasting rule is edited (`permission_card_pattern_100.txt`).
        r"^  Enter:save  │  Esc:cancel",
        r"a:approve",
        # The card's own action row, which a 50-column footer drops `a:approve` from.
        r"a approve +\| +s request changes",
        # Below 40 columns the row holds `a approve` alone, above the card's plain border: the
        # input box's border names the model (`plan_approval_{34,20}.txt`, 2.0.31, 2026-12-31).
        r"^  │ +a approve +│\n  ╰─+╯$",
        r"Grok Build may run",
        _SIGN_IN.marker,
        _SIGNED_OUT.marker,
        _EXIT_NOTICE,
        # The Remote Control panel drawn over the composer (`remote_*_120.txt`, 2.0.25,
        # 2026-12-28). A dialog, so no keyed path types into it or reads the composer behind it.
        r"^ *┌─ Remote Control ─.*─┐ *$",
    ),
    owner_dialogs=(_SIGN_IN, _SIGNED_OUT),
    exit_confirm=_EXIT_NOTICE,
    # The turn's command died with it and `StopCancelled` fired (2.0.25,
    # `docs/acceptance-2026-12-21-grok-quit-mid-turn.md`).
    exit_ends_turn=True,
    # The command menu, framed by two rules directly above the input box, its highlighted
    # entry first (`command_menu_open_120.txt`). Typed key by key it is fuzzy and replaces the
    # draft with that entry (`/p` became `/personas`, `command_menu_fuzzy_120.txt`); `Enter`
    # runs it. A one-entry menu (`/remote`, `remote_menu_120.txt`, 2.0.25, 2026-12-28) is drawn
    # one column further left, with the entry at three spaces instead of four.
    command_menu=(
        r"^  ─{3,}[^\n]*\n {3,4}❯ (?P<first>/\S+)[^\n]*(?:\n {6,}\S[^\n]*)*\n  ─{3,}[^\n]*\n  ╭"
    ),
    # No menu: the row directly above the input box is not the menu's closing rule. A
    # bracketed paste, as the guarded send types, opens none with arguments
    # (`adopt_line_pasted_{160,100,50}.txt`); a bare command may (`suggestion_pasted_over_100.txt`)
    # or may not (`command_pasted_bare_160.txt`). Swept over every recorded Grok screen
    # (`test_grok_controls.py`).
    menu_absent=r"(?:\A|\n)(?!  ─)[^\n]*\n  ╭[^\n]*\n  │ ❯",
)


#: The hourly screen check, in a throwaway home with no login (BL-155). Grok Build opens on
#: its sign-in chooser; `Esc` ("Continue signed out") leaves it for the composer under the
#: signed-out notice, and a typed line there shows as a draft
#: (`tests/fixtures/grok_migration/throwaway_home/`, Grok 2.0.15 at 120 columns, 2026-12-20).
#: No shell mode: Grok's `!` line is unmeasured.
GROK_SCREEN_CHECK = ScreenCheck(opening_keys=("Escape",), idle_dialog=_SIGNED_OUT)

#: What a rollover types into a Grok successor (DEC-115). Grok runs staged-planning's Grok host,
#: which writes handoff envelopes, and takes Claude Code's command spelling: measured adopting
#: on Grok 2.0.25 with staged-planning 5.1.0 (`docs/acceptance-2026-12-18-grok-rollover.md`).
GROK_ADOPT_TEMPLATE = "/planning:executing-plans --adopt-handoff {handoff_id}"
