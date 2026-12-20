"""How Grok Build 2.0.13 draws its screens, for a `cursor-agent` pane verified to run it.

The vendor's channel switch points the `cursor-agent` alias at Grok Build, which draws other
screens and takes other keys than legacy Cursor. A pane keeps the program it started with, so
the terminal reads each pane with the declarations of the program it was verified to run
(`domain/cli_generation.py`), and these are Grok's.

Every pattern is backed by a capture under `tests/fixtures/grok_migration/`, at 100 and 50
columns: Stage 1 Task 1.1 (signed in and signed out) and the wrapped drafts and trust keys
measured on 2026-12-07 in a disposable, signed-out home.

- **Composer.** A rounded box at the bottom: `│ ❯ <draft>` and `│   <continuation>` rows,
  closed by `╰─ … <model> · <mode> ─╯`, then a hint line, a version line, and any
  status line the owner configured.
- **Busy.** `[stop]` at the end of the spinner row, and the `Ctrl+c:cancel` hint, which is
  drawn only while a turn runs (and on the permission card, which is a dialog first).
- **Dialogs.** The permission card (`N/M:select`), the plan card (`a:approve`), the trust
  question, the sign-in chooser, the signed-out notice, and the exit notice the first
  `Ctrl+D` draws. Sign-in and signed-out are the owner's alone: nothing is typed there.
- **Trust.** The same question as Cursor's, told apart by `Grok Build may run`, which
  survives the 50-column wrap. No row is marked or movable; `y` trusts and `n` quits.
- **Exit.** `Ctrl+D`, then `Ctrl+D` again while `Ctrl+d:press again to quit` is drawn (under a
  second). Only from an idle composer: the keys are not measured over a draft or a turn.
"""

from __future__ import annotations

from dataclasses import replace

from remote_agents.ports.provider_descriptor import (
    ComposerScreen,
    OwnerDialog,
    ProviderDescriptor,
    TrustDialog,
)
from remote_agents.ports.screen_check import ScreenCheck

GROK_TRUST_DIALOG = TrustDialog(
    question="Do you trust the contents of this directory?",
    affirmative="Yes, proceed",
    negative="No, quit",
    cursor="",
    identifies_by="Grok Build may run",
    answer_keys=("y", "n"),
)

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
    busy=(r"\[stop\]$", r"Ctrl\+c:cancel"),
    dialogs=(
        r"^ *\d+/\d+:select",
        r"a:approve",
        # The card's own action row, which a 50-column footer drops `a:approve` from.
        r"a approve +\| +s request changes",
        r"Grok Build may run",
        _SIGN_IN.marker,
        _SIGNED_OUT.marker,
        r"Ctrl\+d:press again to quit",
    ),
    owner_dialogs=(_SIGN_IN, _SIGNED_OUT),
    exit_confirm=r"Ctrl\+d:press again to quit",
)


#: The hourly screen check, in a throwaway home with no login (BL-155). Grok Build opens on
#: its sign-in chooser; `Esc` ("Continue signed out") leaves it for the composer under the
#: signed-out notice, and a typed line there shows as a draft
#: (`tests/fixtures/grok_migration/throwaway_home/`, Grok 2.0.15 at 120 columns, 2026-12-20).
#: No shell mode: Grok's `!` line is unmeasured.
GROK_SCREEN_CHECK = ScreenCheck(opening_keys=("Escape",), idle_dialog=_SIGNED_OUT)


def grok_screens(cursor: ProviderDescriptor) -> ProviderDescriptor:
    """The `cursor-agent` descriptor as a Grok Build pane is typed into: Grok's composer and
    trust dialog. No limit screen here; the limit watcher still reads every `cursor-agent`
    pane with Cursor's (`profile_limit_screens`), which is a look that types nothing and does
    not match a Grok screen. Grok's own exhaustion screen is unmeasured (Stage 1)."""
    return replace(
        cursor,
        name="Grok Build",
        composer=GROK_COMPOSER,
        trust_dialog=GROK_TRUST_DIALOG,
        limit_screen=None,
        screen_check=GROK_SCREEN_CHECK,
    )
