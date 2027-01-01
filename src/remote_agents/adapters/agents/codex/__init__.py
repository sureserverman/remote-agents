"""Codex's provider vertical: sessions, usage, hook config, and its descriptor."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from remote_agents.adapters.agents.codex.account_limits import CodexAccountLimitsReader
from remote_agents.adapters.agents.codex.ask_answer import CodexAskAnswers
from remote_agents.adapters.agents.codex.compact import CodexCompact
from remote_agents.adapters.agents.codex.hook_review import highlighted
from remote_agents.adapters.agents.codex.hook_review import menu as hook_review_menu
from remote_agents.adapters.agents.codex.hooks import ACTION_REQUIRED_TITLE, HOOK_LICENCE
from remote_agents.adapters.agents.codex.last_answer import last_answer
from remote_agents.adapters.agents.codex.limit_screen import LIMIT_SCREEN
from remote_agents.adapters.agents.codex.message_route import CodexMessageRoute, takes_messages
from remote_agents.adapters.agents.codex.remote_control import host_remote_control
from remote_agents.adapters.agents.codex.sessions import (
    CodexAppServerClient,
    CodexSessionCatalogue,
)
from remote_agents.adapters.agents.codex.thread_settings import CodexThreadPermissions, daemon_pid
from remote_agents.adapters.agents.codex.thread_watch import RESUME, CodexThreadWatch
from remote_agents.adapters.agents.codex.turn_interrupt import CodexTurnInterrupt
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.profiles import ModelDefaults, ModelDefaultWay, PermissionPreset
from remote_agents.ports.live_permissions import LivePermissionOutcome, LivePermissionsContext
from remote_agents.ports.provider_descriptor import (
    HORIZONTAL_RULE,
    AgentDaemon,
    ComposerScreen,
    HookReviewDialog,
    OwnerDialog,
    ProviderDescriptor,
    TrustDialog,
)
from remote_agents.ports.screen_check import ScreenCheck
from remote_agents.ports.thread_permissions import ThreadPermissionsError
from remote_agents.ports.worktree_store import ProjectWorktreeFolders


class _CodexLivePermissions:
    """Codex's live choices and their session-addressed applier over the shared daemon."""

    choices = (
        PermissionPreset.APPROVE_FOR_ME,
        PermissionPreset.ASK,
        PermissionPreset.FULL_ACCESS,
    )
    note = None

    def __init__(self, daemon: CodexThreadPermissions, context: LivePermissionsContext) -> None:
        self._daemon = daemon
        self._context = context

    async def apply(self, session_id: SessionId, preset: PermissionPreset) -> LivePermissionOutcome:
        if preset not in self.choices:
            return LivePermissionOutcome.refused("that choice is not a live Codex choice")
        thread = await self._context.present_conversation(session_id)
        if thread is None:
            return LivePermissionOutcome.refused("its conversation could not be read")
        try:
            await self._daemon.apply(thread, preset)
        except ThreadPermissionsError as error:
            return LivePermissionOutcome.refused(error.reason)
        return LivePermissionOutcome.done()


def _sessions(
    project_paths: Mapping[ProjectId, Path],
    worktree_folders: ProjectWorktreeFolders | None = None,
    *,
    version: str | None = None,
) -> CodexSessionCatalogue:
    return CodexSessionCatalogue(
        project_paths, CodexAppServerClient(), worktree_folders=worktree_folders
    )


def descriptor() -> ProviderDescriptor:
    """This provider's declared capability set (ARCH-04).

    Its Remote Control is a property of
    the shared app-server daemon this machine runs, which is a host fact with no session to
    hang off. Constructed here with its default collaborators; everything below
    `tests/live` injects its own, so nothing but the live drill runs a real `codex`.
    """
    daemon = CodexThreadPermissions()
    return ProviderDescriptor(
        ProfileId("codex"),
        glyph="🔷",
        name="Codex",
        # Told after launch on the shared daemon; the effort word is open in the schema and
        # so its levels are not curated here (docs/acceptance-model-defaults.md).
        model_defaults=ModelDefaults(ProfileId("codex"), ModelDefaultWay.AFTER_LAUNCH),
        permission_presets=tuple(PermissionPreset),
        sessions=_sessions,
        # The account reader asks the app server for the plan's windows and keeps the rollout
        # reader behind it for session reads and as the fallback (sub-plan 01, DEC-061 as
        # amended). Its `codex` child is reclaimed through `Backend.close_usage_readers`.
        usage=CodexAccountLimitsReader(),
        hooks="codex",
        activity=HOOK_LICENCE,
        remote_control=host_remote_control(),
        # Presets are applied to the thread on the shared daemon, never passed as launch flags:
        # a flag runs the TUI off the daemon and so without Remote Control (v0.70.0).
        thread_permissions=daemon,
        loaded_threads=daemon,
        # The same three explicit presets may be changed on a running session.
        live_permissions=lambda context: _CodexLivePermissions(daemon, context),
        # Read each time a session's detail is drawn, so a daemon that hangs may hold it for less
        # than a preset is given.
        turn_interrupt=lambda activity, present_conversation: CodexTurnInterrupt(
            CodexThreadPermissions(timeout=3.0), present_conversation
        ),
        # Read while an ask is shown, and once more for its answer, which is then waited for.
        ask_answers=lambda context: CodexAskAnswers(
            CodexThreadPermissions(timeout=5.0),
            context.present_conversation,
        ),
        # Within what `application.message_delivery` gives a route to say it is ready, so a daemon
        # that hangs is an answer, and the message is pasted.
        message_route=lambda context: CodexMessageRoute(
            CodexThreadPermissions(timeout=4.0),
            context.present_conversation,
            context.pane_title,
        ),
        compact=lambda context: CodexCompact(
            CodexThreadPermissions(timeout=4.0),
            context.present_conversation,
            context.pane_title,
        ),
        last_answer=last_answer,
        # Heard for as long as the session runs. Its questions to the daemon are few and short.
        thread_watch=lambda context: CodexThreadWatch(
            CodexThreadPermissions(timeout=5.0), context.present_conversation
        ),
        step_source="its daemon",
        # The shared daemon runs every turn and outlives the tmux server, keeping the label of
        # the pane it started from; `doctor` reads it (BL-147, DEC-140).
        daemon=AgentDaemon(
            pid=daemon_pid,
            stop_hint="stop Codex's app-server daemon (`codex app-server daemon stop`)",
            takes_messages=lambda: takes_messages(daemon),
            tells_a_listener=lambda: daemon.offers(RESUME),
        ),
        # Observed in the managed Codex TUI while a native local approval is open (BL-034,
        # DEC-063): Codex animates the bracket (`[ ! ]` and `[ . ]` alternate), so one
        # non-space glyph is admitted there, and the project name after the separator varies.
        # Anchored at the start, so a title that merely contains the marker does not match.
        # Moved here from `application.activity` (BL-131).
        action_required_title=ACTION_REQUIRED_TITLE,
        # Measured 2026-09-28 on codex-cli 0.158.0, which redrew the dialog (acceptance
        # 2026-09-09 § 9): "Trust this folder?" under a `Folder access` heading, the cursor
        # still on the **affirmative** -- the opposite of claude's, which is the whole reason
        # the keys are computed from the capture rather than fixed. The negative no longer
        # quits: it goes to the Agent Command Center, and a decline force-stops the pane when
        # it does not exit (`decline_trust`).
        #
        # 0.153.4-0.155.1 asked "Do you trust the contents of this directory?", which
        # cursor-agent draws word for word; that dialog is no longer recognised as codex's.
        trust_dialog=TrustDialog(
            question="Trust this folder?",
            affirmative="Trust and continue",
            negative="Back to Agent Command Center",
            cursor="›",
            # Not an answer, for the reason claude's declaration gives: the heading codex draws
            # above its question.
            identifies_by="Folder access",
        ),
        # Measured on 0.155.1 (`docs/acceptance-2026-09-22-composer-states.md`, captures in
        # `tests/fixtures/panes/codex/`). The composer is the last `› ` line (a `! ` line is shell
        # mode, deliberately not matched, so it reads UNKNOWN)
        # with the model line (`<model> · <dir>`) under it. Its placeholder stays drawn while a
        # turn runs, so busy is `• Working (… esc to interrupt)`, its bullet `•` or `◦`. The
        # rate-limit and hook prompts are from the binary's strings (not raised on screen) and are
        # matched loosely: a false DIALOG holds a message, a missed one types into a prompt.
        composer=ComposerScreen(
            # A `/compact` and a `!` command are turns to its daemon and fire no hook of ours
            # (`docs/acceptance-compact.md`).
            busy_outside_a_turn=True,
            # 0.158.0 draws a hint line under the model line while the composer is empty
            # (`← for agents · ? for shortcuts`, `idle_0158.txt`). Without it here the model line
            # read as a draft, every idle pane as COMPOSING, and every stop was refused.
            # 0.159.0 keeps a right-aligned `⚠ 1 warning · f2 to view` there when the hint
            # line goes -- while a draft is in the composer (`composed_0159_warning.txt`) --
            # and every Codex draft read as not seen until it was allowed.
            # 0.169.0 wraps a model line too long for the pane onto indented lines below it,
            # where 0.168 cut it short with `…` (`idle_0169_wrapped.txt`, 80x24 before a client
            # attaches). The draft is the shortest that leaves a footer, so an empty composer
            # still reads its placeholder alone. A later draft line holding ` · ` is then read
            # short, and the read-back refuses the send rather than submitting it. The footer's
            # lines, its hint line among them, are every indented line to the end; the lookahead
            # checks that once, so the pattern stays linear in the screen.
            # 0.174.0 draws a full-width rule above and below the composer (`idle_0174.md`).
            # The one below sits between the draft and the footer; it is removed as one of
            # `decorations` below before this is matched, so the pattern never names it.
            composer=(
                r"^› (?=[^\n]*(?:\n  [^\n]*)*\Z)"
                r"(?P<draft>[^\n]*(?:\n  [^\n]*)*?)\n  [^\n]* · [^\n]*(?:\n  [^\n]*)*\Z"
            ),
            # Shell mode puts `!` where `›` was (`composed_shell_mode.txt`); 0.158.0 moved its
            # `Shell mode` label to a line of its own (`composed_shell_mode_0158.txt`); 0.169.0
            # wraps the model line as above (`composed_shell_mode_0169_wrapped.txt`); 0.174.0's
            # rule under the line is a decoration (`composed_shell_mode_0174.txt`).
            shell=(
                r"^!(?=[^\n]*(?:\n  [^\n]*)*(?:\n +Shell mode)?\Z)"
                r"[^\n]*(?:\n  [^\n]*)*?\n  [^\n]* · [^\n]*(?:\n  [^\n]*)*(?:\n +Shell mode)?\Z"
            ),
            placeholders=(r"Ask Codex to do anything", r"Ask a follow-up question"),
            # Any column-0 bullet carrying `esc to interrupt`: Codex heads the line with its
            # reasoning summary (`• Planning edits (9s • esc to interrupt)`), not always `Working`.
            # The bullet is a spinner: `•` and `◦` alternate frame by frame (`busy_hollow.txt`).
            busy=(r"^[•◦] [^\n]*esc to interrupt",),
            # The running turn's own status line carries its timer: `• Working (5s • esc to
            # interrupt)`, `• Planning edits (1m 05s • esc to interrupt)`. Measured on 0.170.0 at
            # a resume after a tmux-only crash (`busy_0170_survivor.txt`). Its boot draws its MCP
            # start in the same slot (`Booting MCP server:`, `Starting MCP servers`, strings in the
            # 0.170.0 binary), so those headers are excluded, as is any transcript line without
            # the timer (BL-137, DEC-142).
            running_turn=(
                r"^[•◦] (?!Booting MCP server|Starting MCP servers)[^\n]*"
                r"\((?:\d+[hms] ?)+• esc to interrupt\)",
            ),
            # While it streams its answer Codex draws no busy line at all, but its title leads with
            # a braille spinner for the whole turn (`⠋ Count to 150 | workspace`), dropped when
            # the turn ends (measured 2026-09-23).
            busy_title=(r"^[\u2800-\u28ff] ",),
            # A long paste folds to `[Pasted Content 2969 chars]` (`composed_long.txt`).
            folded=(r"\[Pasted Content \d+ chars\]",),
            # The command menu, directly above the composer, the entry `Enter` runs marked `›`
            # and every description two or more spaces after its name (`composed_menu_*.txt`,
            # 0.179.0, 2026-12-22). An older Codex drew it *under* the composer, where it hid the
            # model line (`composed_slash.txt`): that screen shows no composer, so no `Enter`.
            command_menu=(
                r"^› (?P<first>/\S+) {2,}\S[^\n]*(?:\n {2,}\S[^\n]*)*"
                r"\n› (?=/[^\n]*(?:\n  [^\n]*)*\Z)"
            ),
            # Arguments close the menu, and so does a command Codex does not have. Then the row
            # above the composer's rule is blank (`composed_command_*.txt`), or is Codex's `⚠` usage
            # warning under a blank one (`idle_0174.txt`). An argument it knows opens a menu of its
            # own, whose marked value has to be the one typed (`composed_argument_menu_*.txt`). The
            # argument is on the command's own row: Codex runs a bare first row and drops the rest
            # (`composed_command_lines_*.txt`).
            menu_absent=(
                r"\n(?:[ \t\xa0]*(?:\n[ \xa0]*⚠ [^\n]*)?"
                r"|› (?P<value>(?!/)\S+)(?: {2,}[^\n]*)?(?:\n {2,}\S[^\n]*)*)"
                r"\n[─━═]{3,}[^\n]*\n› /\S+[ \xa0]+(?(value)(?P=value)[ \xa0]*\n|\S)"
                r"(?![\s\S]*\n› )"
            ),
            dialogs=(
                r"^  Press enter to (?:confirm|continue)",
                r"^  Would you like to run the following command\?",
                r"Approaching rate limits",
                r"Hooks need review",
            ),
            # 0.171.0 opens a fresh session on it when its plugin hooks are new or changed
            # (`dialog_hooks_review_0171.txt`, a real pane, 2026-11-20). Trusting hooks lets them
            # run outside the sandbox, so only the owner answers it (BL-146): it stays in
            # `dialogs` above, so nothing is typed into it, and is named here for the surfaces.
            # The owner-dialog marker is the dialog's own shape, not its phrase: its title alone
            # on a row, then its menu's "Trust all and continue" row within a few rows. A pane
            # that merely shows the words (a diff, a transcript) is no owner dialog; the loose
            # `dialogs` entry above still refuses to type there, the safe direction.
            hook_review=HookReviewDialog(
                hook_review_menu,
                3,
                daemon.current_hook_set,
                highlighted,
                trust_row=2,
                title="Hooks need review",
                waiting=daemon.hooks_waiting,
            ),
            owner_dialogs=(
                OwnerDialog(
                    marker=(
                        r"^ {0,4}Hooks need review$(?:\n.*){1,8}?\n.{0,4}\d\. Trust all and"
                        r" continue$"
                    ),
                    names="a hook review",
                ),
            ),
            # 0.158.0: `/exit` mid-turn prints "Disconnected from this task. Any running work
            # continues." and the app server finished the turn 23 s later (`task_complete`);
            # `Esc` aborted it (`turn_aborted`, reason `interrupted`) and left the composer
            # empty. Measured 2026-09-28 in a disposable CODEX_HOME.
            interrupt=("Escape",),
            # 0.174.0 draws a full-width rule above and below the composer (`idle_0174.md`).
            decorations=(HORIZONTAL_RULE,),
        ),
        # Measured 2026-09-28 (`docs/acceptance-2026-09-28-limit-screens.md`); read off the pane
        # by the limit-screen watch, because this agent reports no limit event of its own.
        limit_screen=LIMIT_SCREEN,
        # staged-planning's Codex planning plugin, reached as a `$` skill mention:
        # Codex takes a skill by that name, not as a `/` command.
        adopt_template="$planning:executing-plans --adopt-handoff {handoff_id}",
        # Asked to write a handoff note at a path, then to read one (BL-119); measured by
        # Sub-plan 5 Task 2.6 on a real session.
        note_rollover=True,
        # Measured 2026-12-06 on 0.174.0: a dummy key and a trusted project reach the idle
        # composer; with the daemon off, the pane runs its own app server and nothing outlives
        # it. Nothing is submitted, so no turn runs; a request it makes at start with the dummy
        # key is refused. The startup update check is off: an outdated Codex (0.165 on the macOS
        # drill host, 2026-12-20) opened its second start on "Update available", not the composer.
        screen_check=ScreenCheck(
            files={
                ".codex/auth.json": '{"OPENAI_API_KEY": "sk-screen-check-not-a-key"}\n',
                ".codex/config.toml": (
                    "check_for_update_on_startup = false\n"
                    '[projects."{project}"]\ntrust_level = "trusted"\n'
                ),
            },
            environment={"CODEX_HOME": "{home}/.codex"},
            arguments=("-c", "features.daemon_auto_start=false"),
            shell_mode=True,
        ),
    )
