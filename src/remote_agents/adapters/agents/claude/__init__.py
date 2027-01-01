"""Claude's provider vertical: sessions, usage, hook config, and its descriptor."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

from remote_agents.adapters.agents.claude.hooks import HOOK_LICENCE
from remote_agents.adapters.agents.claude.limit_screen import LIMIT_SCREEN
from remote_agents.adapters.agents.claude.limits_source import LIMITS_SOURCE, ClaudeLimitsSource
from remote_agents.adapters.agents.claude.mode_steps import ClaudeLivePermissions
from remote_agents.adapters.agents.claude.remote_control_default import REMOTE_CONTROL_DEFAULT
from remote_agents.adapters.agents.claude.sessions import ClaudeSessionCatalogue
from remote_agents.adapters.agents.claude.telemetry_events import telemetry_event
from remote_agents.adapters.agents.claude.telemetry_launch import telemetry_launch
from remote_agents.adapters.agents.claude.usage import ClaudeUsageReader
from remote_agents.adapters.agents.claude.usage_api import ClaudeUsageApiReader
from remote_agents.domain.models import ProfileId, ProjectId
from remote_agents.domain.profiles import (
    LaunchPermissions,
    ModelDefaults,
    ModelDefaultWay,
    PermissionPreset,
)
from remote_agents.ports.ask_answer import AskAnswerContext, AskAnswers
from remote_agents.ports.provider_descriptor import (
    ComposerScreen,
    ExitTasks,
    ProviderDescriptor,
    TrustDialog,
)
from remote_agents.ports.screen_check import ScreenCheck
from remote_agents.ports.session_telemetry import AgentTelemetry, TelemetryRecords
from remote_agents.ports.turn_interrupt import InterruptKey
from remote_agents.ports.worktree_store import ProjectWorktreeFolders

#: The composer's top rule. A session whose conversation carries a name draws it into this rule
#: near its right end (`──── ra-<id> ─`), and `--remote-control ra-<id>` gives it that name: on
#: 2.1.346 three resumed panes drew it (`idle_named_session.txt`). Every pattern that finds the
#: box by this rule takes the name too, or a named pane reads UNKNOWN and is never idle.
_TOP_RULE = r"─{10,}(?: \S[^\n]* ─+)?"


def _sessions(
    project_paths: Mapping[ProjectId, Path],
    worktree_folders: ProjectWorktreeFolders | None = None,
    *,
    version: str | None = None,
) -> ClaudeSessionCatalogue:
    return ClaudeSessionCatalogue(project_paths, worktree_folders=worktree_folders)


def _ask_answers(context: AskAnswerContext) -> AskAnswers:
    # Loaded by the service only: the hook loads this package on every turn.
    from remote_agents.adapters.agents.claude.ask_answer import ask_answers

    return ask_answers(context)


def _usage(hop: ClaudeUsageReader, limits_switch: Callable[[], str] | None, home: Path | None):
    """The hop reader alone, or the switch in front of it and the usage API behind the switch.

    Without a switch -- the default reader set, a test double's composition -- the hop reader
    is the capability, as it was before the API existed. With one, the API reader is built with
    the hop as its fallback and the selector decides per read (DEC-061, amended: opt-in).
    """
    if limits_switch is None:
        return hop
    return ClaudeLimitsSource(limits_switch, ClaudeUsageApiReader(fallback=hop, home=home), hop)


def descriptor(
    *,
    context_window: int | None = None,
    context_window_stated: bool = False,
    limits_path: Path | None = None,
    context_directory: Path | None = None,
    limits_switch: Callable[[], str] | None = None,
    home: Path | None = None,
    telemetry_records: TelemetryRecords | None = None,
) -> ProviderDescriptor:
    """This provider's declared capability set (ARCH-04).

    `remote_control` stays a declared None (DEC-061). Claude *has* a Remote Control, but its
    subject is a live owned pane, so it rides the terminal port rather than this field. The
    absence here is a statement about the subject, not about the capability — reading it as
    "Claude cannot be remote-controlled" would be exactly backwards.

    The two keyword arguments exist because exactly one capability is owner-configurable:
    the context-window ceiling reaches the reader only when the owner stated one (DEC-061 —
    a reader supplying its own ceiling would be inventing it).
    """
    return ProviderDescriptor(
        ProfileId("claude"),
        # An eight-spoked asterisk: a star shape, so it cannot be read as a fifth state
        # circle beside 🟢🟡🔴⚪. It was shared by `claude-remote` until 0.41.0 retired that
        # spelling -- the registry resolved it through this descriptor rather than the
        # vertical declaring a second one for a single provider, which is still how a future
        # second spelling would reach a mark.
        glyph="✳️",
        name="Claude",
        # Measured 2026-12-22 on 2.1.356: a launch with `--permission-mode` starts in the
        # mode named, whatever its own settings say. A resume passes the same argument.
        permission_presets=tuple(PermissionPreset),
        launch_permissions=LaunchPermissions.reviewed(
            ProfileId("claude"),
            PermissionPreset.ASK,
            PermissionPreset.APPROVE_FOR_ME,
            PermissionPreset.FULL_ACCESS,
        ),
        model_defaults=ModelDefaults(
            ProfileId("claude"),
            ModelDefaultWay.LAUNCH,
            ("low", "medium", "high", "xhigh", "max"),
        ),
        # Measured on 2.1.358 (`docs/acceptance-claude-mode-steps.md`): Shift+Tab steps between
        # Ask (manual) and Approve for me (auto) on an idle pane. Full access is launch-only
        # (OD-2): its mode is not in an Ask or Approve session's cycle; only a session started
        # with it has bypass permissions in the cycle.
        live_permissions=ClaudeLivePermissions,
        # One `Esc` ended an answer and a running command, and a typed draft stayed (2.1.356,
        # 2026-12-22, `docs/acceptance-2026-12-21-claude-interrupt.md`). `Ctrl+C` did too, but
        # Claude exits on a second one.
        turn_interrupt=InterruptKey(
            "Escape",
            keeps_draft=True,
            cut_off=r"^(?:\s+⎿\s+|∷ )Interrupted · What should Claude do instead\?$",
        ),
        ask_answers=_ask_answers,
        sessions=_sessions,
        usage=_usage(
            ClaudeUsageReader(
                context_window=context_window,
                context_window_stated=context_window_stated,
                # Where the status-line hop records the plan's windows; the composition root
                # hands it down from `ProductionPaths`, and a set built without one reads nothing.
                limits_path=limits_path,
                # Where the same hop keeps each managed session's own context figure (DEC-146).
                context_directory=context_directory,
                telemetry=telemetry_records,
            ),
            limits_switch,
            home,
        ),
        limits_source=LIMITS_SOURCE,
        remote_control_default=REMOTE_CONTROL_DEFAULT,
        hooks="claude",
        activity=HOOK_LICENCE,
        step_source="a hook of its own",
        telemetry=AgentTelemetry(telemetry_launch, telemetry_event),
        # **Measured on Claude Code 2.1.358 (2026-12-26)**, in a throwaway home: 2.1.358
        # reworded the dialog and dropped the "Accessing workspace:" and "Quick safety check"
        # lines (`docs/acceptance-2026-09-09-trust-dialogs.md` §10; capture in
        # `tests/fixtures/panes/claude/dialog_trust.txt`). The old 2.1.263-wording dialog is
        # no longer recognised, which is the safe direction: it fails closed rather than
        # matching on a question it no longer asks.
        #
        # The options are still unnumbered and the cursor still rests on the **negative**,
        # which is why this project reads the rows off the capture instead of sending a bare
        # Enter: on this dialog a bare Enter answers "No, exit" and the agent leaves.
        trust_dialog=TrustDialog(
            question="Trust this folder?",
            affirmative="Yes, I trust this folder",
            negative="No, exit",
            cursor="❯",
            # **Not the affirmative.** An identifier that restates an answer is two markers
            # dressed as three: any screen carrying the question and the answer — a file of
            # this project's own fixtures, displayed in a pane — satisfies both at once.
            # The line 2.1.358 prints above the options is no answer, so it is a third string
            # a screen has to carry independently. If a later version drops the phrase the
            # parser stops recognising the dialog, which is the safe direction.
            identifies_by="Files here can run code without asking.",
        ),
        # Measured on 2.1.280 (`docs/acceptance-2026-09-22-composer-states.md`, captures in
        # `tests/fixtures/panes/claude/`). The composer is the `❯ ` line between two full-width
        # rules at the bottom, with up to twelve status lines under it: the owner's status line
        # is a command and may print several (model and usage, then one line per plan in flight;
        # four under the composer on 2026-09-23, `busy_plan_status.txt`), and the three this
        # allowed until 0.47.1 read that pane as UNKNOWN, so every message was refused. Dialogs
        # and the spinner are matched on their own, so the count bounds only how far below the
        # composer the screen may end. In shell mode the line
        # starts `!` and anything submitted there runs as a command, so it is not matched: a
        # shell-mode screen reads UNKNOWN, never IDLE. The
        # empty composer stays drawn while a turn runs, so busy is the spinner: a column-0 glyph
        # and an ellipsis (`✽ Puzzling…`); the finished line (`✻ Worked for 7s · done`) has none.
        composer=ComposerScreen(
            composer=r"^"
            + _TOP_RULE
            + r"\n❯ ?(?P<draft>[^\n]*(?:\n  [^\n]*)*?)\n─{10,}(?:\n[^\n]*){0,12}\Z",
            # Shell mode puts `!` where `❯` was (`composed_shell_mode.txt`).
            shell=r"^" + _TOP_RULE + r"\n![^\n]*(?:\n  [^\n]*)*?\n─{10,}(?:\n[^\n]*){0,12}\Z",
            busy=(r"^[✻✽✶✳✢·*] \S[^\n]*…",),
            # The footer a finished turn leaves, and the line an Esc leaves (it fires no hook);
            # `turn_states/claude/{finished_footer,interrupted}.txt`, Claude 2.1.282. Both are
            # matched as Claude draws them, whole: the footer at column 0, where answer text never
            # starts, and the interrupt line with its exact indent and wording, so an answer that
            # merely mentions one does not end its own turn (DEC-104's residual names the rest).
            turn_ended=(
                r"^✻ \S+ for (?:\d+[hm] )*\d+s · done\b",
                r"^  ⎿\s+Interrupted · What should Claude do instead\?$",
                # The same words after an answer was cut off, at column 0 (`interrupted_answer.txt`,
                # Claude 2.1.356).
                r"^∷ Interrupted · What should Claude do instead\?$",
            ),
            # The planning plugin's plan-progress band, drawn between the turn's footer and the
            # box (`idle_under_plan_band.txt`, `busy_plan_status.txt`): a gear, a plan name,
            # then a progress bar. The bar is what makes it a band and not a transcript line.
            status_bands=(r"^\s*(?:└─\s*)?⚙ \S.*▐[█░]*▌",),
            # The same band once it has sub-plan rows: Claude boxes it, `├─ ` before a middle
            # sub-plan and `└─ ` before the last (`idle_named_session.txt`, Claude 2.1.346). Only
            # a rounded box holding a band row is removed, never a box of answer text.
            status_panels=(
                r"^╭─[─✕]*╮\n(?:│[^\n]*\n)*?│ (?:[├└]─ )?⚙ \S[^\n]*▐[█░]*▌[^\n]*\n"
                r"(?:│[^\n]*\n)*╰─+╯$",
            ),
            # The exit's background-work question (`dialog_exit_background_task.txt`) is a dialog
            # too: an `Enter` onto it confirms "Exit and stop tasks" (R9).
            dialogs=(
                # `Esc` until 2.1.35x, `esc` since: every approval ends on it (`dialog_ask_*.txt`,
                # 2.1.357, 2026-12-23), and a question on its own footer, two columns in.
                r"^ \S[^\n]*\b[Ee]sc to cancel\b",
                # The footer alone may be quoted in an answer, which is indented as it is.
                r"^  ❯ \d+\. \S[^\n]*\n(?:[^\n]*\n)*?"
                r"  (?:\S[^\n]* · )?enter to (?:select|confirm) · esc to cancel$",
                r"^ Do you want to proceed\?",
                r"^  Background work is running\n  The following will stop when you exit:$",
            ),
            # `/exit` with background work running (`dialog_exit_background_task.txt`, 2.1.353,
            # 2026-12-19): Enter on the resting first choice ended the program and its shell.
            exit_tasks=ExitTasks(
                dialog=(
                    r"^  Background work is running\n  The following will stop when you exit:\n"
                    r"(?:[^\n]*\n)*?  ❯ 1\. Exit and stop tasks\n    2\. Move to background and"
                    r" exit\n    3\. Stay\n\n  enter to confirm · esc to cancel$"
                ),
                keys=("Enter",),
            ),
            # A long paste folds to `[Pasted text #1]` (`composed_long.txt`).
            folded=(r"\[Pasted text #\d+[^\]]*\]",),
            # The command menu is drawn directly above the composer's top rule, the exact
            # match first (`composed_slash.txt`); `Enter` runs that first entry.
            command_menu=(
                r"^  (?P<first>/(?!remote-control is active\b)\S+)[^\n]*"
                r"(?:\n(?:  /\S+| {10,}\S)[^\n]*)*\n" + _TOP_RULE + r"\n[❯!]"
            ),
            # No menu row in the run of rows directly above the composer's top rule: from the
            # last blank row (or the top) down to the rule, no row starts as a menu entry does
            # (`  /`). The planning band and the effort hint may sit there; a menu always has a
            # `  /` row there. Measured on both real screens of a `/` command with arguments
            # (`composed_slash_arguments.txt`, `..._banded.txt`, 2.1.289) and swept over every
            # Claude fixture (`test_slash_command_arguments.py`).
            # Remote Control's own `  /remote-control is active` notice is no menu, in either
            # pattern: a fresh pane with no planning band draws it right there (2.1.316).
            menu_absent=(
                r"(?:\A|\n[ \t\xa0]*\n)"
                r"(?:(?!  /(?!remote-control is active\b))(?=[^\n]*\S)[^\n]*\n)*"
                + _TOP_RULE
                + r"\n❯"
            ),
        ),
        # Read out of the 2.1.284 bundle (`docs/acceptance-2026-09-28-limit-screens.md`). Claude
        # reports the stop through `StopFailure`, so this is read for its hint, not watched for.
        limit_screen=LIMIT_SCREEN,
        # The planning plugin is a Claude Code plugin, reached as a `/` command.
        adopt_template="/planning:executing-plans --adopt-handoff {handoff_id}",
        # Asked to write a handoff note at a path, then to read one (BL-119); measured by
        # Sub-plan 5 Task 2.6 on a real session.
        note_rollover=True,
        # Measured 2026-12-06 on 2.1.337: onboarding done, the dummy key's last 20 characters
        # approved and the project trusted reach the composer, under a 401 notice about remote
        # managed settings: the dummy key is sent at start and refused. Nothing is submitted, so
        # no turn runs.
        screen_check=ScreenCheck(
            files={
                ".claude.json": (
                    '{"hasCompletedOnboarding": true, '
                    '"customApiKeyResponses": '
                    '{"approved": ["00000000000000000000"], "rejected": []}, '
                    '"projects": {"{project}": {"hasTrustDialogAccepted": true}}}\n'
                ),
            },
            environment={"ANTHROPIC_API_KEY": "sk-ant-screen-check-00000000000000000000"},
            shell_mode=True,
        ),
    )
