"""Cursor's provider vertical: sessions, usage, and its descriptor."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from functools import partial
from pathlib import Path

from remote_agents.adapters.agents.cursor.generation import (
    CURSOR,
    CURSOR_VERSION_LINE,
    GROK,
    GROK_VERSION_LINE,
)
from remote_agents.adapters.agents.cursor.grok_conversations import GrokConversations
from remote_agents.adapters.agents.cursor.grok_screens import grok_screens
from remote_agents.adapters.agents.cursor.grok_usage import GrokUsageReader
from remote_agents.adapters.agents.cursor.hooks import HOOK_LICENCE
from remote_agents.adapters.agents.cursor.limit_screen import LIMIT_SCREEN
from remote_agents.adapters.agents.cursor.limits_source import LIMITS_SOURCE, CursorLimitsSource
from remote_agents.adapters.agents.cursor.sessions import CursorSessionCatalogue
from remote_agents.adapters.agents.cursor.usage import CursorUsageReader
from remote_agents.adapters.agents.cursor.usage_api import CursorUsageApiReader
from remote_agents.domain.models import ProfileId, ProjectId
from remote_agents.ports.provider_descriptor import (
    BLOCK_BAND,
    HORIZONTAL_RULE,
    ComposerScreen,
    DeclaredProgram,
    ProfilePrograms,
    ProviderDescriptor,
    TrustDialog,
)
from remote_agents.ports.worktree_store import ProjectWorktreeFolders


def _sessions(
    conversations: GrokConversations,
    project_paths: Mapping[ProjectId, Path],  # noqa: ARG001
    worktree_folders: ProjectWorktreeFolders | None = None,  # noqa: ARG001,
    *,
    version: str | None = None,
) -> CursorSessionCatalogue:
    # Cursor's catalogue is workspace-blind; the parameters keep the factory contract one
    # shape for every provider. Grok's own session record answers the resume question.
    return CursorSessionCatalogue(conversations)


def _usage(
    limits_switch: Callable[[], str] | None, home: Path | None
) -> CursorUsageReader | CursorLimitsSource:
    """The constant reader alone, or the switch in front of it and the usage API behind it.

    Without a switch -- the default reader set, a test double's composition -- the constant
    reader is the capability, as it was before the API reader existed. With one, the router
    decides per account read, and off is still the constant answer (DEC-061/087: opt-in).
    """
    constant = CursorUsageReader()
    if limits_switch is None:
        return constant
    return CursorLimitsSource(
        limits_switch,
        CursorUsageApiReader(home=home),
        constant,
        # After the channel switch nothing renews the API's login; Grok's own usage answers
        # when it lapses (OD-1).
        fallback=GrokUsageReader(home=home),
    )


def descriptor(
    *, limits_switch: Callable[[], str] | None = None, home: Path | None = None
) -> ProviderDescriptor:
    """This provider's declared capability set (ARCH-04).

    `hooks` names the user-level `stop` hook (`hooks.py`, measured 2026-10-09), which is what
    lets the prompt relay queue for Cursor (DEC-099). `remote_control` stays a declared None.
    `usage` is deliberately NOT None:
    a session read answers "I publish nothing", which renders as "not reported by this
    agent"; a None here
    would render "no conversation matched yet" forever (DEC-061 — the two must never
    conflate; the fold regression test pins the consequence). The account read answers the
    same unless the owner's switch is wired and on (`_usage`).

    The two keyword arguments are the owner's switch for the account read and the home the
    Cursor CLI's login lives under, both handed down by the composition root (DEC-046).
    """
    conversations = GrokConversations(home)
    cursor = ProviderDescriptor(
        ProfileId("cursor-agent"),
        glyph="🔶",
        name="Grok",
        sessions=partial(_sessions, conversations),
        # A restart resume launches `--resume <id>` only for an id Grok's own record holds for
        # the session's folder, while the alias runs Grok (Task 4.2, measured 2026-12-08).
        confirm_resume=conversations.holds,
        usage=_usage(limits_switch, home),
        hooks="cursor",
        activity=HOOK_LICENCE,
        # Measured 2026-09-09 on 2026.09.08-6caf4ff: up 0.66 s after launch, cursor on the
        # **affirmative**, and drawn **inside a box** -- so the `▶` is not the first character
        # of its row (`│` is) and the directory path wraps across two rows. The parser looks
        # for the glyph anywhere on a row for exactly this dialog.
        #
        # It also offers direct keys (`[a]`, `[q]`) and says so on screen. This project does
        # not use them: arrows-and-Enter is the one route identical across all three dialogs,
        # and a single letter sent into the wrong screen types a letter.
        trust_dialog=TrustDialog(
            question="Do you trust the contents of this directory?",
            affirmative="Trust this workspace",
            negative="Quit",
            cursor="▶",
            identifies_by="Workspace Trust Required",
        ),
        # Measured on 2026.09.18 (`docs/acceptance-2026-09-22-composer-states.md`, captures in
        # `tests/fixtures/panes/cursor/`). The composer is the last `  → ` line, continued by
        # four-space lines, with the status line (`Auto · allowlist · …`, which wraps in a narrow
        # pane) under it. Its placeholder stays drawn while a turn runs; busy is `ctrl+c to stop`
        # or the `Working`/`Running` spinner. **The busy hint disappears while an approval is up**
        # and the "Tell the agent what to do instead" box is drawn where the composer is, so both
        # are dialogs, checked first. The trust box stays drawn after it is answered; its live
        # form is told by the navigation hint.
        composer=ComposerScreen(
            composer=(
                r"^  → (?P<draft>[^\n]*(?:\n    [^\n]*)*?)\n"
                # Build2026.10.22's half-block band between composer and status is one of
                # `decorations` below, removed before this is matched.
                r"(?:  (?! )[^\n]*\n){0,3}  (?! )[^\n]*·[^\n]*\Z"
            ),
            placeholders=(r"Plan, search, build anything", r"Add a follow-up"),
            # While a turn runs, `ctrl+c to stop` is drawn right-aligned on the composer line
            # itself (`busy*.txt`, 2026.09.18 and 2026.10.01). It is not a draft: read as one,
            # the submit a relay just made was never seen to clear.
            # The hint is tried first: `^\s*` matched first would swallow the leading run of a
            # line holding the hint alone, leaving `ctrl+c to stop` to read as the draft.
            draft_line=r"\s{2,}ctrl\+c to stop\s*$|^\s*",
            # Build2026.10.22 draws a half-block band above and below the composer
            # (`idle_20261022.txt`), and its approval dialog holds a rule.
            decorations=(HORIZONTAL_RULE, BLOCK_BAND),
            # Shell mode puts `!` where `→` was (`stop_sequence/cursor_shell_mode_*.txt`).
            shell=(
                r"^  ! [^\n]*(?:\n    [^\n]*)*?"
                r"\n(?:  (?! )[^\n]*\n){0,3}  (?! )[^\n]*·[^\n]*\Z"
            ),
            busy=(r"ctrl\+c to stop", r"^ \S+ (?:Working|Running)\b"),
            dialogs=(
                r"^ Run this command\?",
                r"Skip & tell the agent what to do instead",
                r"^  → Tell the agent what to do instead",
                r"Use arrow keys to navigate, Enter to select",
            ),
        ),
        # Measured 2026-09-28 (`docs/acceptance-2026-09-28-limit-screens.md`); read off the pane
        # by the limit-screen watch, because this agent reports no limit event of its own.
        limit_screen=LIMIT_SCREEN,
        # Legacy Cursor runs no planning host that writes handoff envelopes, so it adopts
        # none. A pane read as Grok rolls over with Grok's line (`grok_screens`, BL-123).
        adopt_template=None,
        # Never measured writing a handoff note where asked (BL-119), so not offered.
        note_rollover=False,
        # 2026.12.04 refuses a dummy `CURSOR_API_KEY` ("The provided API key is invalid") and
        # asks for a login without one (2026-12-06), so its screens are never checked (OD-1).
        limits_source=LIMITS_SOURCE,
        screen_check=None,
        # Grok Build binds F2, and the channel switch makes this profile run it. Reserved so the
        # console's prefix-F2 forward reaches a cursor-agent pane; legacy Cursor binds no
        # function key, so it costs that program nothing it had.
        reserved_keys=frozenset({"F2"}),
    )
    # The vendor's channel switch repoints this alias at Grok Build, so one profile id names two
    # programs (BL-154). The fields above are legacy Cursor's; Grok's are declared here, and
    # shared code reads both through the registry's program table, never by this name.
    return replace(
        cursor,
        programs=ProfilePrograms(
            own=CURSOR,
            own_label="Cursor",
            others=(
                # Grok draws `Grok Build` where Cursor drew `Cursor`
                # (`tests/fixtures/grok_migration/`, 2026-12-07).
                DeclaredProgram(
                    GROK,
                    "Grok",
                    grok_screens(cursor),
                    hook="grok",
                    banners=("Grok Build",),
                    version_line=GROK_VERSION_LINE,
                ),
            ),
            launches=GROK,
            # Grok Build also runs Claude- and Codex-format hooks; this switch was measured to
            # stop it running the Claude ones (grok-build-migration Stage 1 handoff). Legacy
            # Cursor ignores it.
            environment={"GROK_CLAUDE_HOOKS_ENABLED": "0"},
            # The screen check tells the two apart by their `--version` lines (BL-155).
            own_version_line=CURSOR_VERSION_LINE,
        ),
    )
