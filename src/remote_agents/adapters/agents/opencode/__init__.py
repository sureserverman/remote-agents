"""OpenCode's provider vertical: sessions, usage, its activity plugin, and its descriptor."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

from remote_agents.adapters.agents.opencode.compact import session_compact
from remote_agents.adapters.agents.opencode.hooks import HOOK_LICENCE
from remote_agents.adapters.agents.opencode.key_store import OpenCodeKeyStore
from remote_agents.adapters.agents.opencode.last_answer import last_answer
from remote_agents.adapters.agents.opencode.limits_source import LIMITS_SOURCE
from remote_agents.adapters.agents.opencode.message_route import message_route
from remote_agents.adapters.agents.opencode.permissions import (
    OpenCodeLivePermissions,
    OpenCodeSessionRules,
)
from remote_agents.adapters.agents.opencode.sessions import (
    OpenCodeCliRunner,
    OpenCodeSessionCatalogue,
)
from remote_agents.adapters.agents.opencode.usage import (
    ModelWindows,
    OpenCodeAccountLimitsReader,
    OpenCodeLimitsSource,
    OpenCodeUsageReader,
)
from remote_agents.domain.models import ProfileId, ProjectId
from remote_agents.domain.profiles import ModelDefaults, ModelDefaultWay, PermissionPreset
from remote_agents.ports.agent_control import AgentControl
from remote_agents.ports.agent_server import AgentServers
from remote_agents.ports.provider_descriptor import (
    HORIZONTAL_RULE,
    ComposerScreen,
    ProviderDescriptor,
    ProviderRuntime,
    RuntimeContext,
)
from remote_agents.ports.screen_check import ScreenCheck
from remote_agents.ports.worktree_store import ProjectWorktreeFolders


def _sessions(
    project_paths: Mapping[ProjectId, Path],
    worktree_folders: ProjectWorktreeFolders | None = None,
    *,
    version: str | None = None,
) -> OpenCodeSessionCatalogue:
    return OpenCodeSessionCatalogue(
        project_paths,
        OpenCodeCliRunner(version),
        worktree_folders=worktree_folders,
    )


#: Where this provider's shared service records its own settings, relative to the home.
#: Stated here beside the hook path because it is the same directory: `hooks.py` owns the
#: `opencode.json` entry, and the service's `service.json` sits in it.
_SERVICE_RELATIVE_PATH = Path(".config/opencode/service.json")


def _runtime() -> ProviderRuntime:
    """What OpenCode needs outside its pane, for the generation in hand.

    Both factories ask the version first: generation 2 runs its sessions on a server and can
    pair this host, generation 1 has neither, and a version nobody has probed answers like v1
    rather than starting a server that generation does not have.
    """
    from remote_agents.adapters.agents.opencode.control import OpenCodeControl
    from remote_agents.adapters.agents.opencode.engines import OpenCodeEngines
    from remote_agents.adapters.agents.opencode.pairing import OpenCodePairing
    from remote_agents.adapters.agents.opencode.server import (
        OpenCodeServer,
        servable_version,
    )
    from remote_agents.adapters.agents.opencode.shared import SharedOpenCodeServers

    def servers(context: RuntimeContext):
        pairing = host_pairing(context)
        if pairing is None:
            return None
        private = OpenCodeServer(
            executable=context.executable,
            state_directory=context.state_directory,
            environment=context.environment,
            activity_directory=context.activity_directory,
        )
        shared = SharedOpenCodeServers(pairing, context.state_directory, context.activity_directory)
        return OpenCodeEngines(private, shared, pairing)

    def control(server_owner: AgentServers, context: RuntimeContext) -> AgentControl:
        return OpenCodeControl(server_owner, context.activity_directory)

    def host_pairing(context: RuntimeContext):
        if not servable_version(context.version):
            return None
        return OpenCodePairing(
            executable=context.executable,
            settings_path=context.home / _SERVICE_RELATIVE_PATH,
            environment=context.environment,
        )

    return ProviderRuntime(servers=servers, control=control, host_pairing=host_pairing)


def _usage(
    limits_switch: Callable[[], str] | None, home: Path | None
) -> OpenCodeUsageReader | OpenCodeLimitsSource:
    """The local reader alone, or the owner's opt-in account reader in front of it.

    A caller that names no home gets no model windows: the reader would otherwise ask the
    service of whoever runs it.
    """
    constant = OpenCodeUsageReader(windows=None if home is None else ModelWindows(home=home))
    if limits_switch is None:
        return constant
    return OpenCodeLimitsSource(limits_switch, OpenCodeAccountLimitsReader(home=home), constant)


def descriptor(
    *, limits_switch: Callable[[], str] | None = None, home: Path | None = None
) -> ProviderDescriptor:
    """This provider's declared capability set (ARCH-04).

    `hooks` names the plugin install this provider accepts, added 2026-09-06. OpenCode publishes
    no hook-command mechanism, which is why this capability was a declared `None` for as long as
    it was; what it does publish is a plugin API, and `install-agent-hooks --provider opencode`
    writes one entry naming a file this project generates. The capability answers "can this
    provider be wired to report activity", and it can.

    `remote_control` stays a declared `None`: OpenCode has no host-level toggle (DEC-061 --
    absence is declared, never invented).

    `limit_screen` stays a declared `None`: no terminal-failure or quota-stop screen was
    measured for OpenCode, so no inferred stop is admitted from its pane. The account route's
    documented meter has a `limited` flag, but the reader maps only measured fields and no
    terminal-failure claim replaces captured evidence.

    `trust_dialog` stays a declared `None` too, and it is the one absence with a keypress behind
    it: OpenCode raises no folder-trust question on any host measured (fourteen seconds, twice,
    into a directory it had never been asked about -- `docs/acceptance-2026-09-09-trust-dialogs.md`
    section 3), so a Trust button on one of its sessions would send arrow keys and an Enter into
    a live prompt with no question on it. Said here rather than left to the field's default,
    because four other artifacts describe this vertical as *declaring* the absence and a reader
    who came looking found nothing to read (DEC-009).

    `reserved_keys` is a reading of this agent's own keybinds rather than a policy: OpenCode
    binds `F2` to `model_cycle_recent` (opencode.ai/docs/keybinds, read 2026-09-13; Shift+F2
    cycles the other way and the leader is Ctrl+X). The F-key console binds its function keys as
    tmux *root* bindings, which take a key from every pane on the socket. This declaration is
    what lets the prefix followed by F2 reach the model switch (DEC-178); without it nothing
    would. Only plain `F2` belongs in the set: Shift+F2 is a different tmux key name and the
    console binds no shifted function key.
    """
    return ProviderDescriptor(
        ProfileId("opencode"),
        # A triangle, and the shape is the whole reason. Every *status* mark this project
        # draws is a circle, so no provider mark may be one; codex and cursor took the two
        # diamonds and claude the star, which left the purple square sharing a primitive with
        # codex's diamond -- a square and a rotated square, in adjacent hues, which is the
        # pair that collapses first under red-green colour-vision deficiency. Changed on the
        # owner's instruction 2026-09-09 after the gate evaluator raised it. A triangle is the
        # one basic shape nothing else here uses, so the four now differ by shape alone and
        # colour is only the second signal (DEC-010).
        glyph="🔺",
        name="OpenCode",
        # Told after launch through its session model route; variants depend on the chosen
        # model, so no effort levels are curated here (docs/acceptance-model-defaults.md).
        model_defaults=ModelDefaults(ProfileId("opencode"), ModelDefaultWay.AFTER_LAUNCH),
        # No `APPROVE_FOR_ME`: OpenCode has nothing that reviews a request for the owner.
        permission_presets=(
            PermissionPreset.ASK,
            PermissionPreset.FULL_ACCESS,
            PermissionPreset.PROVIDER_DEFAULT,
        ),
        server_permissions=OpenCodeSessionRules(),
        # Ask me and Full access may be changed on a running session through its session rules;
        # "Approve for me" is not a choice OpenCode has (BL-176).
        live_permissions=OpenCodeLivePermissions,
        sessions=_sessions,
        usage=_usage(limits_switch, home),
        hooks="opencode",
        runtime=_runtime(),
        message_route=message_route,
        compact=session_compact,
        last_answer=last_answer,
        activity=HOOK_LICENCE,
        limits_source=LIMITS_SOURCE,
        key_store=OpenCodeKeyStore(home if home is not None else Path.home()),
        # tmux's spelling, not Textual's: this set is handed to `tmux bind-key`/`send-keys`,
        # which knows `F2` and not `f2`.
        reserved_keys=frozenset({"F2"}),
        # Measured on 1.18.30 and 1.18.32 (`docs/acceptance-2026-09-22-composer-states.md`,
        # captures in `tests/fixtures/panes/opencode/`). The composer is the `┃` box closed by
        # `╹▀▀▀`, whose last inner line is the agent/model line (`Build · <model>`); its text lines
        # are the draft. The empty box stays drawn while a turn runs, so busy is the footer's
        # `esc interrupt`.
        #
        # Since 2.x a footer plugin (the owner's plan-progress status line, measured 2026-12-18
        # on 2.6.4: `busy_plan_footer.txt`, `idle_plan_footer.txt`) draws its rows under the
        # footer row and squeezes `esc interrupt` out of it. So the box may have any rows under
        # it once OpenCode's own footer row (`ctrl+p commands`) comes first: rows below that
        # are a plugin's -- but never another box's bottom, so a box quoted in the transcript
        # above cannot match in place of the one in use; the short tail takes no box's bottom
        # either, so a box quoted just above a compact composer is not read in its place
        # (BL-166). And busy is also the footer's left
        # slot holding the spinner (`■`/`⬝` frames, or `[⋯]` with animations off): OpenCode
        # draws it there only while a turn runs, and the working folder there otherwise (its
        # `prompt.footer.status` slot). Only those frames were measured: under a footer plugin,
        # a busy state drawing other glyphs there would read IDLE.
        composer=ComposerScreen(
            composer=(
                r"^(?P<draft>(?:[ \t]*┃[^\n]*\n)*?)[ \t]*┃[ \t]+\S+ · [^\n]*\n"
                r"[ \t]*╹▀+[^\n]*"
                r"(?:(?:\n(?![ \t]*╹▀)[^\n]*){0,4}"
                r"|\n[^\n]*ctrl\+p commands[^\n]*(?:\n(?![ \t]*╹▀)[^\n]*)*)\Z"
            ),
            placeholders=(r'Ask anything… ".*"',),
            busy=(
                r"^[ \t]*\S+[ \t]+esc interrupt",
                r"^[ \t]*╹▀+[^\n]*\n[ \t]*(?:[■⬝]{2,}|\[⋯\])",
            ),
            dialogs=(
                r"△ Permission required",
                r"Allow once +(?:Allow always|Always allow) +Reject",
                # The overlays it draws over the box (measured 2026-12-20 on 2.6.4,
                # `dialog_overlay_*.txt`): the ctrl+p palette and the model and agent pickers
                # open on a title row closed by `esc` at its right; the slash menu is a boxed
                # list of `/command  description` rows. Each leaves the box and its footer row
                # in view, so read alone the screen would pass for IDLE or COMPOSING (BL-166).
                r"^[ \t]+\S[^\n]*\S[ \t]{3,}esc[ \t]*$",
                r"^[ \t]*┃ /[a-z][\w-]* +\S[^\n]*┃[ \t]*$",
            ),
            draft_line=r"^[ \t]*┃",
            # A bracketed paste past about 150 characters is drawn folded (measured 2026-12-20 on
            # 2.6.4, `composed_long.txt`: 150 stayed whole, 167 and 200 folded). A cross-root
            # adopt request with a worktree root is that long.
            folded=(r"\[Pasted ~\d+ lines?\]",),
            # None measured yet; declared so a rule added around the box changes no reading.
            decorations=(HORIZONTAL_RULE,),
        ),
        # staged-planning ships the handoff writer on OpenCode (DEC-SP-039). The composer has
        # no command menu, so the guarded send refuses a text starting with `/` (DEC-099), and
        # OpenCode starts a skill named in plain text: the template names it in plain text.
        adopt_template="run the executing-plans skill with --adopt-handoff {handoff_id}",
        # A fresh OpenCode 2.6.4 carried on from the note it was pointed at
        # (`docs/acceptance-2026-12-21-opencode-note-rollover.md`).
        note_rollover=True,
        # Measured 2026-12-06 on 1.19.3: it reaches its composer with no login at all. Its
        # shell mode was never measured (`composer.shell` is None), so only the draft is read.
        # `--standalone` since 2.4.5 (measured 2026-12-08): by default the client starts or
        # joins a background service on one fixed port, and from the check's own home it
        # cannot join the owner's, so it dies "port 49374 already in use". A private server
        # draws the same screens and leaves nothing running, as Codex's daemon-off check does.
        screen_check=ScreenCheck(arguments=("--standalone",)),
        step_source="our plugin in its server",
    )
