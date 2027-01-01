"""Opt-in live proof: "Rollover now" hands a real plan to a fresh session, on Claude, Codex,
OpenCode, Grok and Pi; on Antigravity the handoff is asked for in chat, with no press.

The master plan's gate runs this on a real host:

    uv run --locked pytest tests/live/test_rollover_live.py -m live_acceptance -q

**What it does.** It builds a throwaway git repository holding the two-stage fixture plan in
`tests/live/fixtures/rollover/` (one marker file per task, a gate per stage) and launches a real
`claude` in it through the service's own `SessionService.launch`. It presses Rollover now
through `Backend.rollovers.press`, the call both surfaces make, waits for the pass to write the
request, and only then types `/planning:executing-plans <plan>` into the pane through the
terminal's guarded send. The Stage 1 gate then reads the request and hands off with
`rule requested`. The pass in `serve` launches the successor and types the adoption template;
the successor verifies and writes `accepted`, and the pass stops the predecessor. After at most
`_DEADLINE`, five things are asserted:

1. the rollover row is COMPLETED;
2. the successor's `accepted` envelope was written. The envelope itself cannot be read
   afterwards, because a completed rollover discards its envelopes (`RolloverPass._finish`).
   The proof is taken from what survives instead: the rollover's own history holds the
   SUCCESSOR_ACCEPTED move, which `_await_adoption` makes only on an `accepted` envelope whose
   `managed_session_id` is the successor this pass launched; and `.<id>.claim` is still in
   `.claude/handoffs/`, the one-shot claim `handoff-envelope.py accept` creates before it
   writes. The envelopes seen by polling the directory every `_POLL_SECONDS` are reported in
   every failure message, but they are not asserted: a pass can take an envelope between two
   polls, so asserting on it would be flaky;
3. the predecessor is ENDED, by the pass's own stop;
4. its tmux session is gone, read from this run's own tmux server, whose listing must succeed;
5. the predecessor's row says `continued as #N`, read through `session_views.rollover_marks`
   and `rollover_note`, as both surfaces draw it.

**What is real.** The `claude` binary and the owner's own login, model and permission mode. The
planning plugin (staged-planning), loaded from its checkout (0.55.0 or later: `--adopt-handoff`
and envelopes). tmux. git. The service's composition: `compose_backend`, the descriptors and
`_local_runtime` built the way `composition/service.py: compose_service` builds them, the
rollover pass from `composition/service.py: build_rollover_pass`, and the reconciler. The pass
and the reconciler run on `serve`'s own loop functions (`_roll_over_periodically`,
`_reconcile_periodically`) at `serve`'s own intervals.

**What is stood in, and why.**

- **No Telegram.** A full `serve` long-polls the owner's bot, and a second poller on the same
  token takes updates from the production service (Telegram allows one `getUpdates` caller).
  So the `ServiceComposition` is built without a bot boundary, and only the two loops this
  proof needs are started. The rollover notifier, which tells the owner of failures only, is a
  list the test reads for its failure message.
- **An isolated state directory.** `ProductionPaths` is rooted at a temporary home: its config
  (with `rollover.auto_rollover = true`), database, intents, key locks and spool. The
  registry names only the fixture repository. tmux runs under a private `TMUX_TMPDIR`, so the
  composition's `tmux -L remote-agents` names a server of this run's own, never the owner's.
- **`claude` is reached through a wrapper.** The installed planning plugin may be older than
  0.55.0, and the curated argv is a bare `claude`. So the temporary home's `.local/bin/claude`,
  the first place `_resolve_profile_executable` looks, is a two-line `sh` script. It `exec`s the
  real binary with `--plugin-dir <checkout>/plugins/claude/planning`, and Claude Code lets that
  copy override the installed one for the session. The Claude pane's `HOME` is still the owner's
  (the curated environment is read from this process), so the login is real.
- **The fixture repository is trusted by the product's own answer.** When the launch comes up
  on the folder-trust dialog, the test answers it through `SessionService.answer_trust`, the
  call behind the bot's trust button. Claude records that answer for the folder, so the
  successor comes up trusted. With `REMOTE_AGENTS_LIVE_PROJECT_ROOT` set, the repository is made
  under that already-trusted root instead, and there is nothing to answer.

**Owned state.** Every provider runs with private HOME and a read-only host
filesystem; for OpenCode the confinement wraps the whole test, as its paragraph below says.
Login credentials are mounted read-only; transcripts, folder trust,
activity and planning records stay in owned fixture storage. Missing credentials,
provider support or explicit hook review remain BLOCKED. Fixture policy is
independent of the normal profile, and no model/provider preference is selected.

**The Antigravity case** presses nothing. The handoff is asked for in the message that starts the
plan, as the owner would in chat, and the service acts on the `ready` envelope alone. It runs
confined, with the owner's login bound read-only. `RA_AGY_STAND_IN=http://127.0.0.1:<port>`, a local
stand-in for the Gemini API, rehearses all of it with no login and no quota.

**The Codex case** runs the local marketplace at this repo's
root, installed only in a short disposable CODEX_HOME. The
existing login is a read-only bwrap mount over an empty non-symlink placeholder.
Only owned fixture roots are writable; HOME, transcripts, hooks, plugin cache and
all generated configuration stay private. No normal model/provider preference or
hook trust is copied. Hook review is an owner prerequisite, never auto-answered.
The source filesystem and normal profile remain read-only. Owned daemon cleanup
uses the retained-directory and pidfd helper even if a pane or test fails.
Its panes share one daemon, as the owner's do, and the drill asserts that only one ever ran. The
binding pass runs on `serve`'s own loop, so a fresh session is bound by the service's real line.

**The OpenCode case** (`-k opencode`) runs the built OpenCode package of this repo's
`planning/`, the only plugin of a throwaway home beside the activity hook. It runs
outside bwrap: the supervisor starts its own `opencode serve` and checks the process it launched
answers with its own pid, which a PID namespace hides. So the test runs itself again inside
bwrap with the host read-only and no PID namespace, only its own scratch root writable: the
supervisor, its tmux and every OpenCode it starts share that confinement, and the server is the
process the supervisor launched. The inner run first proves the owner's home is not writable.
The login is copied, one provider's entry, into that home and deleted afterwards
(rollover-root-causes Sub-plan 5 OD-3), and the model is ollama-cloud/deepseek-v4.1-flash
(OD-2). The service's settings keep OpenCode's shared
service off, so each session runs on a private server that carries its identity (DEC-163).

**The Grok case** (`-k grok`) launches the `cursor-agent` profile through a wrapper that runs Grok
Build in a throwaway home: the checkout's Grok planning package (5.1.0 or later) installed there
with `--trust`, the owner's Grok login bound read-only over an empty placeholder (DEC-145), its
stat compared after. It is confined as the OpenCode case is, so the program reader still sees
Grok's own process. The predecessor is read as Grok before anything is typed, its folder-trust
question is answered by the service's own answer, the successor is typed Grok's adopt line, and
the old session stops by Grok's own keys (backlog-sweep Sub-plan 3 Task 3.4, master OD-21).

**The Pi case** (`-k pi`) launches `pi` through a wrapper that runs it in a throwaway HOME and
agent folder (`PI_CODING_AGENT_DIR`), where the checkout's Pi package (6.0.0 or later) is
installed with `pi install` and the activity extension reports through the throwaway spool. It
runs confined as the OpenCode and Grok cases are, with the host read-only and only its private
scratch root writable. The only credential is the owner's static `opencode-go` API-key entry
copied into a mode-600 `auth.json` (never a refreshable login; the owner's file is compared
after) and removed in cleanup, and the default model is `deepseek-v4.1-flash` (backlog-sweep
Sub-plan 7 Task 1.1, master OD-32). The real predecessor runs the fixture plan to its Stage 1
gate, the service starts a real successor and types
`/skill:executing-plans --adopt-handoff <id>`, the successor adopts, and the predecessor stops
by Pi's own keys.

**The binding cases** (`-k "each_preset or mangled"`) spend no model turn. They launch through the
service under each permission preset, with the whole operator home under `~/.cache`, because the
real activity directory is outside `/tmp` and Codex treats the two differently.

**Opt-in.** It runs only when asked: `-m` naming `live_acceptance` (as the gate command above
does), or `REMOTE_AGENTS_LIVE_ACCEPTANCE=1` as for every other live acceptance test. A plain run
skips it, because it spends real model usage and runs for up to fifteen minutes. **Once asked
for, a missing prerequisite FAILS, naming it** -- never a skip: the master gate reads this run,
and a skip there would be a green that proved nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from _pytest.mark.expression import Expression
from agent_panes import answer_hook_review
from agy_drill import share_left
from codex_home import managed_daemons, retire_codex_home, short_codex_home
from cross_project_writer import WriterJourney
from native_checks import NativeChecks
from native_isolation import (
    claude_command,
    codex_command,
    copy_opencode_login,
    drop_opencode_login,
    owner_codex_login,
    owner_opencode_login,
    sharing_daemon,
)
from owner_channels import channels_over
from planning_checkout import PLANNING

from remote_agents.adapters.agents import codex as codex_provider
from remote_agents.adapters.agents.codex import descriptor as codex_descriptor
from remote_agents.adapters.agents.codex.sessions import CodexAppServerClient
from remote_agents.adapters.agents.codex.thread_settings import CodexThreadPermissions
from remote_agents.adapters.agents.cursor.generation import GROK as GROK_PROGRAM
from remote_agents.adapters.agents.protocols import JsonRpcProcess
from remote_agents.adapters.agents.registry import (
    adopt_templates,
    install_agent_hooks,
    profiles_that_roll_over,
    provider_descriptors,
)
from remote_agents.adapters.agents.thread_binding import FileThreadBindings, thread_of
from remote_agents.adapters.agents.turn_markers import (
    FileConversationMarks,
    FileStartedMarks,
    FileTurnMarkers,
)
from remote_agents.adapters.sqlite.cli_generations import SQLiteCliGenerations
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.folder_bindings import SQLiteFolderBindings
from remote_agents.adapters.sqlite.interrupted_resumes import SQLiteInterruptedResumes
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.sqlite.worktree_store import SQLiteWorktreeStore
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.tmux.composer import composer_draft
from remote_agents.adapters.tmux.profiles import bind_thread_line
from remote_agents.adapters.tmux.runtime import TmuxTerminal
from remote_agents.adapters.workflow.handoff_envelopes import FileHandoffEnvelopes
from remote_agents.adapters.workflow.roots import acceptable_root, handoff_root
from remote_agents.application.commands import (
    AnswerTrustCommand,
    CleanupCommand,
    ForceStopCommand,
    LaunchCommand,
    ResumeCommand,
)
from remote_agents.application.conversations import ConversationCatalogueQuery
from remote_agents.application.prompt_delivery import DeliveryVerdict, delivery_verdict
from remote_agents.application.reconcile import ReconciliationService, SessionLocks
from remote_agents.application.rollover import RolloverReport
from remote_agents.application.session_actions import ROLLOVER, rollover_outcome
from remote_agents.application.session_folders import SessionFolders
from remote_agents.application.session_views import rollover_marks, rollover_note
from remote_agents.application.thread_binding import COMPOSER_PATIENCE_SECONDS
from remote_agents.bootstrap import _RECONCILE_INTERVAL_SECONDS
from remote_agents.composition.backend import (
    ProjectCatalogueProvider,
    compose_backend,
    worktree_parts,
)
from remote_agents.composition.limits_source import limits_switch_from_config
from remote_agents.composition.service import (
    _ROLLOVER_POLL_SECONDS,
    _THREAD_BINDING_POLL_SECONDS,
    ServiceComposition,
    _bind_threads_periodically,
    _reconcile_periodically,
    _roll_over_periodically,
    _serve_with_reconciliation,
    build_permission_apply_pass,
    build_restart_resume,
    build_rollover_pass,
    build_thread_binder,
)
from remote_agents.composition.tui import _local_runtime, _resolve_profile_executable
from remote_agents.config import (
    TelegramSecrets,
    load_config,
)
from remote_agents.domain.cli_generation import CliGeneration, controls_key
from remote_agents.domain.conversations import (
    ConversationReference,
    ConversationState,
    ConversationSummary,
    ProviderConversationId,
    ResolvedConversation,
)
from remote_agents.domain.models import ProfileId, SessionId, SessionRecord, SessionState
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.rollover import TERMINAL, RolloverState
from remote_agents.domain.trust import TrustState
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason
from remote_agents.production import ProductionPaths

from .test_codex_permission_presets import _ThroughWrapper
from .test_codex_tool_shell_identity import _read_seen

_MARKER = "live_acceptance"
_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "rollover"
_PLAN = Path("docs") / "rollover-fixture-plan.md"
_BRANCH = "rollover-fixture"

#: The whole run, from typing the plan command: Preflight, Stage 1, its gate, the handoff, a
#: successor's launch and adoption, and the predecessor's stop.
_DEADLINE = 15 * 60
#: How often the test looks at the store and the handoff directory. Not the pass's clock, which
#: is `serve`'s own `_ROLLOVER_POLL_SECONDS`.
_POLL_SECONDS = 2.0
#: How long a launch may take to come up, trusted, at an idle composer.
_STARTUP_SECONDS = 120.0
#: How long the request may take to be written: two of the pass's ticks.
_REQUEST_SECONDS = 2 * _ROLLOVER_POLL_SECONDS + 15
_GIT_SECONDS = 30


def _asked_for(markexpr: str | None) -> bool:
    """Whether `-m <markexpr>` selects a test *because* it carries `live_acceptance`.

    `live_network_gate.asked_for`'s rule for this marker: true when the expression holds for a
    test marked only `live_acceptance` and fails for an unmarked one. So `live_acceptance`
    asks; an empty expression and `not slow` do not, though the second would select the test.
    """
    if not markexpr:
        return False
    try:
        expression = Expression.compile(markexpr)
    except SyntaxError:
        return False

    def only(marker: str | None):
        def matcher(name: str, /, **_kwargs: object) -> bool:
            return name == marker

        return matcher

    return expression.evaluate(only(_MARKER)) and not expression.evaluate(only(None))


def _opted_in(config: pytest.Config) -> bool:
    return os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") == "1" or _asked_for(
        config.getoption("markexpr", "")
    )


#: The first planning release that writes envelopes and adopts a handoff: 0.55.0 of the old
#: Claude package (protocol v1), whose numbering staged-planning's plugin continues.
_PLANNING_AT_LEAST = (0, 55, 0)


def _blocked(reason: str) -> None:
    """A prerequisite missing from a run that was asked for: a failure, never a skip."""
    pytest.fail(f"BLOCKED: {reason}", pytrace=False)


def _planning_checkout() -> Path:
    """The planning plugin to load, which must write handoff envelopes and adopt a handoff."""
    configured = os.environ.get("REMOTE_AGENTS_PLANNING_PLUGIN_DIR")
    plugin = Path(configured) if configured else PLANNING / "plugins/claude/planning"
    envelope = plugin / "skills" / "executing-plans" / "scripts" / "handoff-envelope.py"
    skill = plugin / "skills" / "executing-plans" / "SKILL.md"
    manifest = plugin / ".claude-plugin" / "plugin.json"
    if not manifest.is_file() or not envelope.is_file():
        _blocked(f"no planning plugin with handoff envelopes at {plugin}")
    if "--adopt-handoff" not in skill.read_text(encoding="utf-8"):
        _blocked(f"the planning plugin at {plugin} cannot adopt a handoff")
    version = str(json.loads(manifest.read_text(encoding="utf-8")).get("version", "0"))
    parts = tuple(int(piece) for piece in version.split(".")[:3] if piece.isdigit())
    if parts < _PLANNING_AT_LEAST:
        # An older plugin ignores the request and adopts nothing: fifteen minutes of waiting
        # that would fail with no word of why.
        _blocked(f"the planning plugin at {plugin} is {version}; the rollover needs 0.55.0+")
    return plugin.resolve()


def _prerequisites(config: pytest.Config) -> tuple[Path, Path]:
    """The real `claude` and the planning checkout, or a skip naming what is missing."""
    if not _opted_in(config):
        pytest.skip(
            "BLOCKED: not asked for; run with `-m live_acceptance` or "
            "REMOTE_AGENTS_LIVE_ACCEPTANCE=1 (a real Claude run, up to 15 minutes)"
        )
    for needed in ("tmux", "git", "bwrap"):
        if shutil.which(needed) is None:
            _blocked(f"executable_missing: {needed}")
    claude = _resolve_profile_executable("claude", Path.home())
    if claude is None:
        _blocked("executable_missing: claude")
    if not (Path.home() / ".claude" / ".credentials.json").is_file():
        _blocked("claude is not logged in (no ~/.claude/.credentials.json)")
    return claude, _planning_checkout()


def _key(prefix: str) -> str:
    return f"{prefix}-{date.today()}-{uuid4()}"


def _git(repo: Path, *arguments: str) -> None:
    completed = subprocess.run(
        ["git", "-C", str(repo), *arguments],
        capture_output=True,
        text=True,
        timeout=_GIT_SECONDS,
        check=False,
    )
    assert completed.returncode == 0, f"git {' '.join(arguments)}: {completed.stderr}"


def _fixture_repository(parent: Path) -> Path:
    """A fresh repository on its own branch, holding the fixture plan and nothing else.

    `--template=` keeps the owner's git template out: its hooks untrack `docs/plans/` and
    `.claude/`, which would make the plan a file git does not know.
    """
    repo = Path(tempfile.mkdtemp(prefix="ra-rollover-", dir=parent)).resolve()
    _git(repo, "init", "-q", "--template=", "-b", _BRANCH)
    for name, value in (
        ("user.name", "remote-agents live test"),
        ("user.email", "live-test@remote-agents.invalid"),
        ("commit.gpgsign", "false"),
    ):
        _git(repo, "config", name, value)
    (repo / _PLAN).parent.mkdir(parents=True)
    shutil.copyfile(_FIXTURES / "fixture-plan.md", repo / _PLAN)
    shutil.copyfile(_FIXTURES / "gitignore", repo / ".gitignore")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "Initial commit: the rollover fixture plan")
    return repo


def _isolated_home(root: Path, repo: Path, wrappers: dict[str, str]) -> ProductionPaths:
    """A temporary operator home: config with the switch on, a registry naming only `repo`,
    and in its `.local/bin` one `sh` wrapper per name, each running its line."""
    paths = ProductionPaths.for_home(root)
    paths.ensure_directories(include_unit_directory=False)
    dev_root = root / "dev"
    dev_root.mkdir()
    registry = root / "registry.yaml"
    registry.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "projects": [
                    {
                        "path": str(repo),
                        "name": "rollover-fixture",
                        "area": "live",
                        "enabled": True,
                        "added": str(date.today()),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    paths.config_path.write_text(
        "\n".join(
            (
                "[paths]",
                f"dev_root = {json.dumps(str(dev_root))}",
                f"registry_path = {json.dumps(str(registry))}",
                f"database_path = {json.dumps(str(paths.database_path))}",
                "",
                "[limits]",
                "max_label_length = 40",
                "project_page_size = 10",
                "activity_poll_seconds = 30",
                "",
                "[rollover]",
                "auto_rollover = true",
                "",
            )
        ),
        encoding="utf-8",
    )
    bin_directory = root / ".local" / "bin"
    bin_directory.mkdir(parents=True)
    for name, line in wrappers.items():
        wrapper = bin_directory / name
        wrapper.write_text(f"#!/bin/sh\n{line}\n", encoding="utf-8")
        wrapper.chmod(0o755)
    return paths


def _codex_prerequisites(config: pytest.Config) -> Path:
    """Use the qualified built writer; never copy normal plugin or hook trust state."""
    if not _opted_in(config):
        pytest.skip("BLOCKED: native acceptance was not requested")
    for needed in ("tmux", "git", "bwrap"):
        if shutil.which(needed) is None:
            _blocked(f"executable_missing: {needed}")
    codex = _resolve_profile_executable("codex", Path.home())
    if codex is None:
        _blocked("executable_missing: codex")
    if not (PLANNING.parent / ".agents/plugins/marketplace.json").is_file():
        _blocked(f"no local Codex marketplace at {PLANNING.parent}")
    return codex


def _install_codex_plugin(command: tuple[str, ...], root: Path, codex_home: Path) -> None:
    """Install only in the fixture, without setting hook trust or model/provider preferences."""
    checkout = PLANNING
    for args in (
        ("plugin", "marketplace", "add", str(checkout.parent), "--json"),
        ("plugin", "add", "planning@staged-planning", "--json"),
    ):
        result = subprocess.run(
            [*command, *args], cwd=root, capture_output=True, text=True, timeout=30
        )
        if result.returncode:
            _blocked(f"isolated local plugin setup failed: {args[:2]} exit{result.returncode}")
    expected = checkout / "plugins/codex/planning/skills/executing-plans/scripts/handoff_v2.py"
    installed = list((codex_home / "plugins/cache").rglob("handoff_v2.py"))
    if not installed or any(path.read_bytes() != expected.read_bytes() for path in installed):
        _blocked("isolated plugin cache does not match the qualified built writer")


def _isolated_codex_home(
    root: Path, repo: Path, codex: Path, codex_home: Path, *, grant_source: bool = True
) -> ProductionPaths:
    """`_isolated_home` for Codex: the same config and registry, a `CODEX_HOME` holding the
    read-only login mount and local plugin, plus isolated entry-point wrappers."""
    # Beside the repository, so it goes with it; the model's only writable folder outside it.
    scratch = repo.parent / "tmp"
    scratch.mkdir()
    (repo / ".claude").mkdir(exist_ok=True)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    native_command = sharing_daemon(
        codex_command(codex, root, codex_home, repo.parent, operator_home=root)
    )
    paths = _isolated_home(
        root,
        repo,
        {
            # The wrapper's own folder first on `PATH`, here and not in the pane's environment:
            # the composition puts every agent's folder ahead of the inherited `PATH`
            # (`composition/tui.py`, `_local_runtime`), and the owner's `~/.local/bin`, where
            # the installed `remote-agents` lives, sorts before this temporary one.
            "codex": f"HOME={shlex.quote(str(root))} CODEX_HOME={shlex.quote(str(codex_home))} "
            f"TMPDIR={shlex.quote(str(scratch))} "
            f'PATH={shlex.quote(str(root / ".local" / "bin"))}:"$PATH" '
            f'exec {shlex.join(native_command)} "$@"',
            "remote-agents": f'exec {shlex.quote(sys.executable)} -m remote_agents "$@"',
        },
    )
    # The planning skills' portfolio files, under the temporary `HOME` the wrapper sets: an empty
    # vault beside the repository and a registry naming nothing. Without them the decisions scan
    # fails at Preflight (`vault_dir is not configured`) and the executor stops to ask.
    vault = repo.parent / "vault"
    (vault / "Portfolio").mkdir(parents=True)
    (root / ".claude").mkdir()
    (root / ".claude" / "portfolio-config.yaml").write_text(
        f"version: 1\nvault_dir: {json.dumps(str(vault))}\n", encoding="utf-8"
    )
    (root / ".claude" / "projects-registry.yaml").write_text(
        "version: 1\nprojects: []\n", encoding="utf-8"
    )
    # `.claude` because a successor in another project records its acceptance here, which its
    # own workspace does not cover. The product grants no such root (see the backlog).
    # BL-144: `grant_source=False` grants nothing in the source project, as the product does,
    # so the drill measures where a cross-project acceptance write lands.
    granted = [str(repo / ".git"), str(repo / ".claude")] if grant_source else []
    roots = ", ".join(json.dumps(root_path) for root_path in [*granted, str(scratch)])
    (codex_home / "config.toml").write_text(
        'approval_policy = "never"\nsandbox_mode = "workspace-write"\n'
        'cli_auth_credentials_store = "file"\n'
        "[sandbox_workspace_write]\n"
        f"writable_roots = [{roots}]\n"
        "exclude_slash_tmp = true\nexclude_tmpdir_env_var = true\n"
        "\n",
        encoding="utf-8",
    )
    _install_codex_plugin(native_command, root, codex_home)
    return paths


@pytest.mark.live_acceptance
async def test_rollover_now_hands_a_real_plan_to_a_fresh_session(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude, planning = _prerequisites(request.config)
    trusted_root = os.environ.get("REMOTE_AGENTS_LIVE_PROJECT_ROOT")
    repo_parent = Path(trusted_root).resolve(strict=True) if trusted_root else tmp_path
    # Short, because a tmux socket path is capped near 104 bytes and `tmp_path` is long.
    tmux_directory = Path(tempfile.mkdtemp(prefix="ra-roll-", dir="/tmp"))
    # Set before anything runs tmux: `tmux -L remote-agents` resolves its socket under
    # `$TMUX_TMPDIR/tmux-$UID`, so the composition's own socket name names this run's server.
    monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
    socket = tmux_directory / f"tmux-{os.getuid()}" / "remote-agents"

    repo: Path | None = None
    connection = None
    periodic: list[asyncio.Task] = []
    owners_before = _owner_fingerprint()
    try:
        repo = _fixture_repository(repo_parent)
        (tmp_path / "home").mkdir(mode=0o700, exist_ok=True)
        activity = ProductionPaths.for_home(tmp_path / "home").activity_directory
        native_claude = claude_command(
            claude, tmp_path / "native-claude-home", tmp_path / "home", repo
        )
        paths = _isolated_home(
            tmp_path / "home",
            repo,
            {
                # The pane's `HOME` is the owner's, so the verb would record the root the
                # writer reports in the owner's activity directory: point it at this run's.
                "claude": "export PLANNING_SUPERVISOR_ID_CMD="
                f'"$PLANNING_SUPERVISOR_ID_CMD --activity-dir {shlex.quote(str(activity))}"\n'
                f"exec {shlex.join(native_claude)} "
                # `--add-dir` takes many values, so it goes first and "$@" cannot join it.
                f"--add-dir {shlex.quote(str(planning))} "
                f'--plugin-dir {shlex.quote(str(planning))} "$@"'
            },
        )
        config = load_config(paths.config_path)
        connection = open_database(paths.database_path, migrations=MIGRATIONS)
        harness = _compose(config, connection, paths)
        await _drive(
            harness, repo, periodic, ProfileId("claude"), "/planning:executing-plans", socket
        )
        # Nothing the plan ran reached the owner's own registers.
        assert _owner_fingerprint() == owners_before, (
            "the run changed the owner's project registry, Portfolio roll-ups or root reports"
        )
    finally:
        for task in periodic:
            task.cancel()
        await asyncio.gather(*periodic, return_exceptions=True)
        _kill_server(socket)
        if connection is not None:
            connection.close()
        if repo is not None:
            shutil.rmtree(repo, ignore_errors=True)
        shutil.rmtree(tmux_directory, ignore_errors=True)


@pytest.mark.live_acceptance
async def test_rollover_now_hands_a_real_plan_to_a_fresh_codex_session(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BL-123 for Codex: the same drive, on a real `codex` (module docstring, the Codex case)."""
    codex = _codex_prerequisites(request.config)
    login = owner_codex_login()
    tmux_directory: Path | None = None
    repo_parent: Path | None = None
    codex_home: Path | None = None
    connection = None
    periodic: list[asyncio.Task] = []
    owners_before = _owner_fingerprint()
    login_before = _stat(login)
    try:
        # Short, because a tmux socket path is capped near 104 bytes and `tmp_path` is long.
        tmux_directory = Path(tempfile.mkdtemp(prefix="ra-roll-", dir="/tmp"))
        monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
        socket = tmux_directory / f"tmux-{os.getuid()}" / "remote-agents"
        repo_parent = Path(tempfile.mkdtemp(prefix="ra-rcx-", dir="/tmp"))
        codex_home = short_codex_home()
        global _CODEX_HOME
        _CODEX_HOME = codex_home
        repo = _fixture_repository(repo_parent)
        paths = _isolated_codex_home(tmp_path / "home", repo, codex, codex_home)
        config = load_config(paths.config_path)
        connection = open_database(paths.database_path, migrations=MIGRATIONS)
        harness = _compose(config, connection, paths)
        # The provider's own preset, so no preset is applied after launch. Every managed Codex
        # shares the daemon since DEC-139 moved presets off its argv; once they ran embedded.
        await _drive(
            harness,
            repo,
            periodic,
            ProfileId("codex"),
            "$planning:executing-plans",
            socket,
            permissions=PermissionPreset.PROVIDER_DEFAULT,
        )
        assert len(harness.daemons) == 1, f"more than one daemon ran: {harness.daemons}"
        assert _owner_fingerprint() == owners_before, (
            "the run changed the owner's project registry, Portfolio roll-ups or root reports"
        )
    finally:
        try:
            for task in periodic:
                task.cancel()
            await asyncio.gather(*periodic, return_exceptions=True)
            if tmux_directory is not None:
                _kill_server(tmux_directory / f"tmux-{os.getuid()}" / "remote-agents")
            if connection is not None:
                connection.close()
            # Codex's own transcripts, the one record of what each tool command printed (a
            # gate's `context-usage.py` among them), kept in pytest's kept `tmp_path`.
            if codex_home is not None and (codex_home / "sessions").is_dir():
                with contextlib.suppress(OSError):
                    shutil.copytree(codex_home / "sessions", tmp_path / "codex-sessions")
        finally:
            # After the panes, and whatever failed above: the daemon the TUI started outlives
            # them (BL-133).
            _CODEX_HOME = None
            try:
                # Checked however the drill ended: one that failed partway is the one most likely
                # to have touched the login (BL-135). A home set up no further has no placeholder.
                placeholder = None if codex_home is None else codex_home / "auth.json"
                if placeholder is not None and (placeholder.exists() or placeholder.is_symlink()):
                    assert not placeholder.is_symlink()
                    assert placeholder.stat().st_size == 0, "credential placeholder was written"
                assert _stat(login) == login_before, (
                    "Codex rewrote the owner's auth.json, or the owner's own Codex refreshed it "
                    "meanwhile"
                )
            finally:
                if codex_home is not None:
                    retire_codex_home(codex_home)
                for made in (repo_parent, tmux_directory):
                    if made is not None:
                        shutil.rmtree(made, ignore_errors=True)


#: OD-2 of rollover-root-causes Sub-plan 5: the model the live OpenCode rollover runs on.
_OPENCODE_MODEL = "ollama-cloud/deepseek-v4.1-flash"


def _opencode_prerequisites(config: pytest.Config) -> tuple[Path, Path]:
    """The real `opencode` 2.x and the built OpenCode package, or a failure naming the gap."""
    if not _opted_in(config):
        pytest.skip("BLOCKED: native acceptance was not requested")
    for needed in ("tmux", "git"):
        if shutil.which(needed) is None:
            _blocked(f"executable_missing: {needed}")
    opencode = _resolve_profile_executable("opencode", Path.home())
    if opencode is None:
        _blocked("executable_missing: opencode")
    # In a throwaway home: OpenCode writes its log under HOME even for --version, and the
    # owner's home is read-only in the confined run.
    with tempfile.TemporaryDirectory(prefix="ra-ocv-") as scratch:
        version = subprocess.run(
            [str(opencode), "--version"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            env={
                **os.environ,
                "HOME": scratch,
                "XDG_DATA_HOME": f"{scratch}/data",
                "XDG_STATE_HOME": f"{scratch}/state",
                "XDG_CACHE_HOME": f"{scratch}/cache",
                "XDG_CONFIG_HOME": f"{scratch}/config",
            },
        ).stdout.strip()
    if not version.startswith("opencode v2."):
        _blocked(f"OpenCode 2.x is needed for a private server per session, not {version!r}")
    if not owner_opencode_login().is_file():
        _blocked("OpenCode is not logged in")
    package = PLANNING / "packages" / "opencode"
    writer = package / "skills" / "executing-plans" / "scripts" / "handoff_v2.py"
    if not writer.is_file():
        _blocked(f"no built OpenCode package at {package}")
    return opencode, package.resolve()


def _isolated_opencode_home(
    root: Path, repo: Path, opencode: Path, package: Path
) -> tuple[ProductionPaths, Path]:
    """`_isolated_home` for OpenCode: XDG homes under `root` holding the package and the
    activity hook, the shared service off, and one provider's login copied (OD-3).

    Returns the paths and the copied login, which the caller deletes."""
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    config_home, data_home = root / ".config", root / ".local" / "share"
    state_home = root / ".local" / "state"
    paths = _isolated_home(
        root,
        repo,
        {
            # HOME too: OpenCode also reads skills from `~/.claude` and `~/.agents`, and the
            # owner's would load beside the package under test.
            "opencode": f"HOME={shlex.quote(str(root))} "
            f"XDG_CONFIG_HOME={shlex.quote(str(config_home))} "
            f"XDG_DATA_HOME={shlex.quote(str(data_home))} "
            f"XDG_STATE_HOME={shlex.quote(str(state_home))} "
            f'PATH={shlex.quote(str(root / ".local" / "bin"))}:"$PATH" '
            f'exec {shlex.quote(str(opencode))} "$@"',
            "remote-agents": f'exec {shlex.quote(sys.executable)} -m remote_agents "$@"',
        },
    )
    settings = config_home / "opencode" / "opencode.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(
        json.dumps(
            {
                "$schema": "https://opencode.ai/config.json",
                "model": _OPENCODE_MODEL,
                # No one answers an ask in this run; a web fetch is never the plan's work.
                "permission": {"*": "allow", "webfetch": "deny"},
                "plugin": [str(package)],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    # Read by the service at `paths.home`: off, so every session gets a private server.
    (settings.parent / "service.json").write_text('{"disabled":true}', encoding="utf-8")
    install_agent_hooks(
        settings,
        executable=Path(sys.executable),
        activity_directory=paths.activity_directory,
        provider="opencode",
    )
    plugins = json.loads(settings.read_text(encoding="utf-8"))["plugin"]
    assert str(package) in plugins and len(plugins) == 2, plugins
    # The planning skills' portfolio files under the wrapper's HOME, as the Codex case writes.
    vault = repo.parent / "vault"
    (vault / "Portfolio").mkdir(parents=True)
    (root / ".claude").mkdir()
    (root / ".claude" / "portfolio-config.yaml").write_text(
        f"version: 1\nvault_dir: {json.dumps(str(vault))}\n", encoding="utf-8"
    )
    (root / ".claude" / "projects-registry.yaml").write_text(
        "version: 1\nprojects: []\n", encoding="utf-8"
    )
    return paths, copy_opencode_login(data_home, _OPENCODE_MODEL.split("/", 1)[0])


def _stop_processes_under(home: Path, seconds: float = 10.0, *, prefix: bool = False) -> list[int]:
    """Stop every process whose environment names `home` as HOME -- the OpenCode servers this
    run's wrapper started, which outlive their panes -- and answer the ones left. With
    `prefix`, a HOME anywhere under `home` counts too."""
    mark = f"\0HOME={home}".encode() + (b"/" if prefix else b"\0")

    def ours() -> list[int]:
        found = []
        for name in filter(str.isdigit, os.listdir("/proc")):
            if int(name) == os.getpid():
                continue
            with contextlib.suppress(OSError):
                if mark in b"\0" + Path(f"/proc/{name}/environ").read_bytes():
                    found.append(int(name))
        return found

    for pid in ours():
        with contextlib.suppress(OSError):
            os.kill(pid, 15)
    deadline = time.monotonic() + seconds
    while (left := ours()) and time.monotonic() < deadline:
        time.sleep(0.2)
    for pid in left:
        with contextlib.suppress(OSError):
            os.kill(pid, 9)
    return ours()


@pytest.mark.live_acceptance
async def test_opencode_rollover_live(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BL-123 for OpenCode: the same drive, on a real `opencode` 2.x (module docstring)."""
    opencode, package = _opencode_prerequisites(request.config)
    if os.environ.get(_CONFINED) != "1":
        _run_confined(request)
        return
    _assert_confined()
    scratch = os.environ["TMPDIR"]
    login = owner_opencode_login()
    tmux_directory: Path | None = None
    repo_parent: Path | None = None
    home: Path | None = None
    copied: Path | None = None
    connection = None
    periodic: list[asyncio.Task] = []
    owners_before = _owner_fingerprint()
    login_before = _stat(login)
    try:
        tmux_directory = Path(tempfile.mkdtemp(prefix="ra-roll-", dir=scratch))
        monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
        socket = tmux_directory / f"tmux-{os.getuid()}" / "remote-agents"
        repo_parent = Path(tempfile.mkdtemp(prefix="ra-roc-", dir=scratch))
        repo = _fixture_repository(repo_parent)
        home = tmp_path / "home"
        paths, copied = _isolated_opencode_home(home, repo, opencode, package)
        config = load_config(paths.config_path)
        connection = open_database(paths.database_path, migrations=MIGRATIONS)
        harness = _compose(config, connection, paths)
        await _drive(
            harness,
            repo,
            periodic,
            ProfileId("opencode"),
            "run the executing-plans skill on",
            socket,
        )
        assert _owner_fingerprint() == owners_before, (
            "the run changed the owner's project registry, Portfolio roll-ups or root reports"
        )
    finally:
        try:
            for task in periodic:
                task.cancel()
            await asyncio.gather(*periodic, return_exceptions=True)
            if tmux_directory is not None:
                _kill_server(tmux_directory / f"tmux-{os.getuid()}" / "remote-agents")
            if connection is not None:
                connection.close()
        finally:
            try:
                # Before the copy goes: nothing of this run may still be able to write it.
                left = [] if home is None else _stop_processes_under(home)
                assert not left, f"processes of the throwaway home outlived the run: {left}"
            finally:
                try:
                    if copied is not None:
                        drop_opencode_login(copied)
                        assert not copied.exists(), "the copied OpenCode login is still there"
                    assert _stat(login) == login_before, (
                        "the owner's OpenCode login changed during the run, by this run or the "
                        "owner's own OpenCode"
                    )
                finally:
                    for made in (repo_parent, tmux_directory):
                        if made is not None:
                            shutil.rmtree(made, ignore_errors=True)


#: The staged-planning release whose Grok host writes envelopes with `checkpoint` and accepts a
#: same-folder handoff (backlog-sweep master OD-27).
_GROK_PLANNING_AT_LEAST = (5, 1, 0)
#: Where the inner run's private Grok home sits under the confined root, and its login in it.
_GROK_HOME = "grok-home"
_GROK_LOGIN = f"{_GROK_HOME}/.grok/auth.json"


def _owner_grok_login() -> Path:
    return Path.home() / ".grok" / "auth.json"


def _grok_prerequisites(config: pytest.Config) -> tuple[Path, Path]:
    """The real `grok` 2.x and the Grok planning plugin of `planning/`, or a failure
    naming the gap."""
    if not _opted_in(config):
        pytest.skip("BLOCKED: native acceptance was not requested")
    for needed in ("tmux", "git", "bwrap"):
        if shutil.which(needed) is None:
            _blocked(f"executable_missing: {needed}")
    found = shutil.which("grok")
    if found is None:
        _blocked("executable_missing: grok")
    grok = Path(found).resolve()
    with tempfile.TemporaryDirectory(prefix="ra-grv-") as scratch:
        version = subprocess.run(
            [str(grok), "--version"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env={**os.environ, "HOME": scratch},
        ).stdout.strip()
    if not version.startswith("grok 2."):
        _blocked(f"Grok Build 2.x is needed, not {version!r}")
    login = _owner_grok_login()
    if not login.is_file() or login.stat().st_size == 0:
        _blocked("Grok is not logged in (no ~/.grok/auth.json)")
    plugin = PLANNING / "plugins" / "grok" / "planning"
    manifest = plugin / ".grok-plugin" / "plugin.json"
    writer = plugin / "skills" / "executing-plans" / "scripts" / "handoff-envelope.py"
    if not manifest.is_file() or not writer.is_file():
        _blocked(f"no built Grok planning plugin at {plugin}")
    version = str(json.loads(manifest.read_text(encoding="utf-8")).get("version", "0"))
    parts = tuple(int(piece) for piece in version.split(".")[:3] if piece.isdigit())
    if parts < _GROK_PLANNING_AT_LEAST:
        _blocked(f"the Grok planning plugin at {plugin} is {version}; the rollover needs 5.1.0+")
    return grok, plugin.resolve()


def _isolated_grok_home(
    root: Path, repo: Path, grok: Path, plugin: Path, grok_home: Path
) -> ProductionPaths:
    """`_isolated_home` for Grok: `cursor-agent` runs the real Grok Build with `grok_home` as
    its HOME, holding the planning plugin under test and the owner's login, bound read-only
    there by `_run_confined`.

    The wrapper `exec`s Grok, so the pane's process is Grok itself and the service's own
    reader binds it as Grok. `--always-approve` stands in for the owner's preset, as in Task
    3.1's measurement, so no permission card stops the plan. Claude Code's hooks stay off,
    as the owner's Grok runs them."""
    activity = ProductionPaths.for_home(root).activity_directory
    paths = _isolated_home(
        root,
        repo,
        {
            "cursor-agent": f"export HOME={shlex.quote(str(grok_home))}\n"
            "export PLANNING_SUPERVISOR_ID_CMD="
            f'"$PLANNING_SUPERVISOR_ID_CMD --activity-dir {shlex.quote(str(activity))}"\n'
            f'export PATH={shlex.quote(str(root / ".local" / "bin"))}:"$PATH"\n'
            f'GROK_CLAUDE_HOOKS_ENABLED=0 exec {shlex.quote(str(grok))} --always-approve "$@"',
            "remote-agents": f'exec {shlex.quote(sys.executable)} -m remote_agents "$@"',
        },
    )
    # The plugin under test, trusted in this throwaway home only: a local install asks for it.
    installed = subprocess.run(
        [str(grok), "plugin", "install", str(plugin), "--trust"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env={**os.environ, "HOME": str(grok_home)},
        cwd=grok_home,
    )
    assert installed.returncode == 0, installed.stdout + installed.stderr
    # The planning skills' portfolio files under the wrapper's HOME, as the OpenCode case writes.
    vault = repo.parent / "vault"
    (vault / "Portfolio").mkdir(parents=True)
    (grok_home / ".claude").mkdir(parents=True, exist_ok=True)
    (grok_home / ".claude" / "portfolio-config.yaml").write_text(
        f"version: 1\nvault_dir: {json.dumps(str(vault))}\n", encoding="utf-8"
    )
    (grok_home / ".claude" / "projects-registry.yaml").write_text(
        "version: 1\nprojects: []\n", encoding="utf-8"
    )
    return paths


@pytest.mark.live_acceptance
async def test_grok_rollover_live(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BL-123 for Grok: the same drive, on a real Grok Build behind `cursor-agent` (backlog-sweep
    Sub-plan 3 Task 3.4; real Grok turns on the owner's login, master OD-21). Confined as the
    OpenCode case is, with the owner's Grok login bound read-only into a private Grok home
    (DEC-145) and its stat compared after."""
    grok, plugin = _grok_prerequisites(request.config)
    login = _owner_grok_login()
    if os.environ.get(_CONFINED) != "1":
        login_before = _stat(login)
        _run_confined(request, logins=((login, _GROK_LOGIN),), agent="Grok")
        assert _stat(login) == login_before, (
            "the owner's Grok login changed during the run, by this run or the owner's own Grok"
        )
        return
    _assert_confined()
    scratch = os.environ["TMPDIR"]
    grok_home = Path(os.environ[_CONFINED_ROOT]) / _GROK_HOME
    assert (grok_home / ".grok" / "auth.json").stat().st_size > 0, "the login was not bound"
    tmux_directory: Path | None = None
    repo_parent: Path | None = None
    home: Path | None = None
    connection = None
    periodic: list[asyncio.Task] = []
    owners_before = _owner_fingerprint()
    try:
        tmux_directory = Path(tempfile.mkdtemp(prefix="ra-roll-", dir=scratch))
        monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
        socket = tmux_directory / f"tmux-{os.getuid()}" / "remote-agents"
        repo_parent = Path(tempfile.mkdtemp(prefix="ra-rgk-", dir=scratch))
        repo = _fixture_repository(repo_parent)
        home = tmp_path / "home"
        home.mkdir(mode=0o700)
        paths = _isolated_grok_home(home, repo, grok, plugin, grok_home)
        config = load_config(paths.config_path)
        connection = open_database(paths.database_path, migrations=MIGRATIONS)
        harness = _compose(config, connection, paths)
        await _drive(
            harness,
            repo,
            periodic,
            ProfileId("cursor-agent"),
            "/planning:executing-plans",
            socket,
            program=GROK_PROGRAM,
            trust_successor=True,
        )
        assert _owner_fingerprint() == owners_before, (
            "the run changed the owner's project registry, Portfolio roll-ups or root reports"
        )
    finally:
        try:
            for task in periodic:
                task.cancel()
            await asyncio.gather(*periodic, return_exceptions=True)
            if tmux_directory is not None:
                _kill_server(tmux_directory / f"tmux-{os.getuid()}" / "remote-agents")
            if connection is not None:
                connection.close()
        finally:
            try:
                left = [] if home is None else _stop_processes_under(grok_home)
                assert not left, f"processes of the Grok home outlived the run: {left}"
            finally:
                for made in (repo_parent, tmux_directory):
                    if made is not None:
                        shutil.rmtree(made, ignore_errors=True)


#: Pi's planning package release that writes and adopts handoff envelopes and the Pi CLI tested
#: for the lockstep (backlog-sweep Sub-plan 7).
_PI_PLANNING_AT_LEAST = (6, 0, 0)
_PI_CLI_AT_LEAST = (1, 11, 0)
_PI_MODEL_PROVIDER = "opencode-go"
_PI_MODEL = "deepseek-v4.1-flash"


def _pi_login() -> Path:
    return Path.home() / ".pi" / "agent" / "auth.json"


def _pi_login_snapshot() -> tuple[tuple[int, int, int], str]:
    """The owner's Pi auth file's stat and digest, refusing anything but an owned regular file."""
    source = _pi_login()
    try:
        details = source.lstat()
    except OSError:
        _blocked("Pi is not logged in (no ~/.pi/agent/auth.json)")
    if not stat.S_ISREG(details.st_mode) or details.st_uid != os.getuid():
        _blocked("the Pi login must be an owned regular file")
    if details.st_size == 0:
        _blocked("Pi is not logged in (no ~/.pi/agent/auth.json)")
    try:
        return _stat(source), hashlib.sha256(source.read_bytes()).hexdigest()
    except OSError:
        _blocked("Pi is not logged in (no readable ~/.pi/agent/auth.json)")


def _pi_prerequisites(config: pytest.Config) -> tuple[Path, Path]:
    """The real `pi` and the Pi planning package of `planning/`, or a failure naming
    the gap."""
    if not _opted_in(config):
        pytest.skip("BLOCKED: native acceptance was not requested")
    for needed in ("tmux", "git", "bwrap"):
        if shutil.which(needed) is None:
            _blocked(f"executable_missing: {needed}")
    pi = _resolve_profile_executable("pi", Path.home())
    if pi is None:
        _blocked("executable_missing: pi")
    _pi_login_snapshot()
    with tempfile.TemporaryDirectory(prefix="ra-piv-") as scratch:
        completed = subprocess.run(
            [str(pi), "--version"],
            env={
                "HOME": scratch,
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "PI_OFFLINE": "1",
                "TMPDIR": scratch,
            },
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    printed = completed.stdout.strip().splitlines()[0] if completed.stdout.strip() else ""
    parts = tuple(int(piece) for piece in printed.split(".")[:3] if piece.isdigit())
    if completed.returncode != 0 or len(parts) < 3 or parts < _PI_CLI_AT_LEAST:
        _blocked(
            f"Pi 1.11.0 or later is needed for the rollover, not "
            f"{printed or completed.stderr.strip()!r}"
        )
    package = PLANNING / "packages" / "pi"
    manifest = package / "package.json"
    writer = package / "skills" / "executing-plans" / "scripts" / "handoff-envelope.py"
    if not manifest.is_file() or not writer.is_file():
        _blocked(f"no built Pi package at {package}")
    version = str(json.loads(manifest.read_text(encoding="utf-8")).get("version", "0"))
    parts = tuple(int(piece) for piece in version.split(".")[:3] if piece.isdigit())
    if parts < _PI_PLANNING_AT_LEAST:
        _blocked(f"the Pi planning package at {package} is {version}; the rollover needs 6.0.0+")
    return pi, package.resolve()


def _copy_pi_login(agent_folder: Path) -> Path:
    """Copy only the owner's static `opencode-go` API-key entry into a throwaway agent folder.

    One provider, an entry of `type: "api_key"` only (never the refreshable login) whose key is
    plain like PiKeyStore's, mode 600, never a link, never logged, and removed by
    `_drop_pi_login` however the drill ends. The owner's file is read and compared, never
    written.
    """
    source = _pi_login()
    details = source.lstat()
    if not stat.S_ISREG(details.st_mode) or details.st_uid != os.getuid():
        _blocked("the Pi login must be an owned regular file")
    try:
        document = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _blocked("Pi is not logged in (no readable ~/.pi/agent/auth.json)")
    entry = document.get(_PI_MODEL_PROVIDER) if isinstance(document, dict) else None
    key = entry.get("key") if isinstance(entry, dict) and entry.get("type") == "api_key" else None
    if not (
        isinstance(key, str)
        and key
        and key[0] not in "!$"
        and "$" not in key
        and key.isascii()
        and key.isprintable()
        and " " not in key
    ):
        _blocked(f"Pi has no static plain {_PI_MODEL_PROVIDER} API-key entry to copy")
    agent_folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = agent_folder / "auth.json"
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump({_PI_MODEL_PROVIDER: {"type": "api_key", "key": key}}, handle)
    except BaseException:
        target.unlink(missing_ok=True)  # never a partial login left in a retained tmp_path
        raise
    return target


def _drop_pi_login(copy: Path) -> None:
    copy.unlink(missing_ok=True)
    if copy.exists() or copy.is_symlink():
        raise RuntimeError(f"the copied Pi login is still at {copy}")


def _isolated_pi_home(
    root: Path, repo: Path, pi: Path, package: Path
) -> tuple[ProductionPaths, Path, Path]:
    """`_isolated_home` for Pi: a throwaway HOME and agent folder (`PI_CODING_AGENT_DIR`) with
    the checkout's package installed by `pi install`, the activity extension installed, and only
    the static `opencode-go` key copied in (removed by the caller)."""
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    agent = root / ".pi" / "agent"
    (root / ".claude").mkdir(parents=True, exist_ok=True)
    copied = _copy_pi_login(agent)
    (agent / "settings.json").write_text(
        json.dumps({"defaultProvider": _PI_MODEL_PROVIDER, "defaultModel": _PI_MODEL}, indent=2)
        + "\n",
        encoding="utf-8",
    )
    # The planning skills' portfolio files under the wrapper's HOME, as the OpenCode case writes.
    vault = repo.parent / "vault"
    (vault / "Portfolio").mkdir(parents=True)
    (root / ".claude" / "portfolio-config.yaml").write_text(
        f"version: 1\nvault_dir: {json.dumps(str(vault))}\n", encoding="utf-8"
    )
    (root / ".claude" / "projects-registry.yaml").write_text(
        "version: 1\nprojects: []\n", encoding="utf-8"
    )
    paths = _isolated_home(
        root,
        repo,
        {
            "pi": f"HOME={shlex.quote(str(root))} "
            f"PI_CODING_AGENT_DIR={shlex.quote(str(agent))} PI_OFFLINE=1 "
            f'PATH={shlex.quote(str(root / ".local" / "bin"))}:"$PATH" '
            f'exec {shlex.quote(str(pi))} "$@"',
            "remote-agents": f'exec {shlex.quote(sys.executable)} -m remote_agents "$@"',
        },
    )
    install_agent_hooks(
        agent / "extensions" / "remote-agents.js",
        executable=Path(sys.executable),
        activity_directory=paths.activity_directory,
        provider="pi",
    )
    scratch = repo.parent / "tmp"
    scratch.mkdir(exist_ok=True)
    installed = subprocess.run(
        [str(pi), "install", str(package)],
        cwd=repo,
        env={
            "HOME": str(root),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "LANG": os.environ.get("LANG", "C.UTF-8"),
            "PI_CODING_AGENT_DIR": str(agent),
            "PI_OFFLINE": "1",
            "TMPDIR": str(scratch),
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert installed.returncode == 0, (
        f"pi install {package} failed: {installed.stdout}\n{installed.stderr}"
    )
    settings = json.loads((agent / "settings.json").read_text(encoding="utf-8"))
    assert any(str(package) in str(entry) for entry in settings.get("packages", [])), settings
    assert (agent / "extensions" / "remote-agents.js").is_file(), (
        "the Pi activity extension is missing"
    )
    return paths, agent, copied


def _pi_usage(agent_folder: Path) -> dict[str, float]:
    """What every Pi session in the throwaway agent folder recorded: assistant messages, tokens
    and their computed cost (Pi's session JSONL `message.usage`)."""
    totals = {
        "messages": 0,
        "input": 0,
        "output": 0,
        "cache_read": 0,
        "cache_write": 0,
        "cost_usd": 0.0,
    }
    sessions = agent_folder / "sessions"
    if not sessions.is_dir():
        return totals
    for path in sorted(sessions.rglob("*.jsonl")):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            message = record.get("message") if record.get("type") == "message" else None
            if not isinstance(message, dict) or message.get("role") != "assistant":
                continue
            usage = message.get("usage")
            if not isinstance(usage, dict):
                continue
            totals["messages"] += 1
            totals["input"] += int(usage.get("input", 0) or 0)
            totals["output"] += int(usage.get("output", 0) or 0)
            totals["cache_read"] += int(usage.get("cacheRead", 0) or 0)
            totals["cache_write"] += int(usage.get("cacheWrite", 0) or 0)
            cost = usage.get("cost")
            if isinstance(cost, dict):
                totals["cost_usd"] += float(cost.get("total", 0) or 0)
    return totals


@pytest.mark.live_acceptance
async def test_pi_rollover_live(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BL-183's plan half: the same drive, on a real Pi (backlog-sweep Sub-plan 7 Task 3.1,
    master OD-32). Real Pi turns on the owner's static `opencode-go` key copied into a throwaway
    agent folder, inside bwrap with the host read-only; the owner's auth file is compared after,
    and the copy is removed."""
    pi, package = _pi_prerequisites(request.config)
    login = _pi_login()
    if os.environ.get(_CONFINED) != "1":
        login_before, login_digest = _pi_login_snapshot()
        try:
            output = _run_confined(request, agent="Pi")
            for line in output.splitlines():
                if line.startswith("Pi sessions:"):
                    print(line)
        finally:
            assert _stat(login) == login_before, (
                "the owner's Pi login changed during the run, by this run or the owner's own Pi"
            )
            assert hashlib.sha256(login.read_bytes()).hexdigest() == login_digest, (
                "the owner's Pi login content changed during the run"
            )
        return
    _assert_confined()
    login_before, login_digest = _pi_login_snapshot()
    scratch = Path(os.environ["TMPDIR"])
    tmux_directory = Path(tempfile.mkdtemp(prefix="ra-roll-", dir=scratch))
    monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
    socket = tmux_directory / f"tmux-{os.getuid()}" / "remote-agents"
    repo: Path | None = None
    home: Path | None = None
    copied: Path | None = None
    connection = None
    periodic: list[asyncio.Task] = []
    owners_before = _owner_fingerprint()
    try:
        repo = _fixture_repository(tmp_path)
        home = tmp_path / "home"
        home.mkdir(mode=0o700, exist_ok=True)
        # Known before the setup, so a failure partway through still removes the copy.
        copied = home / ".pi" / "agent" / "auth.json"
        paths, agent, copied = _isolated_pi_home(home, repo, pi, package)
        config = load_config(paths.config_path)
        connection = open_database(paths.database_path, migrations=MIGRATIONS)
        harness = _compose(config, connection, paths, pi_home=home)
        await _drive(
            harness,
            repo,
            periodic,
            ProfileId("pi"),
            "/skill:executing-plans",
            socket,
            trust_successor=True,
        )
        assert (repo / "stage-1.txt").read_text(encoding="utf-8").strip() == "done", (
            "the real Pi did not take the fixture plan through its Stage 1 task"
        )
        usage = _pi_usage(agent)
        assert usage["messages"] > 0, "the real Pi sessions recorded no model usage"
        print(
            "Pi sessions: "
            f"{usage['messages']} assistant messages, input {usage['input']}, "
            f"output {usage['output']}, cache read {usage['cache_read']}, "
            f"cache write {usage['cache_write']}; cost ${usage['cost_usd']:.4f}"
        )
        assert _owner_fingerprint() == owners_before, (
            "the run changed the owner's project registry, Portfolio roll-ups or root reports"
        )
    finally:
        try:
            for task in periodic:
                task.cancel()
            await asyncio.gather(*periodic, return_exceptions=True)
            _kill_server(socket)
            if connection is not None:
                connection.close()
        finally:
            try:
                left = [] if home is None else _stop_processes_under(home)
                assert not left, f"processes of the throwaway home outlived the run: {left}"
            finally:
                try:
                    if copied is not None:
                        _drop_pi_login(copied)
                    assert _stat(login) == login_before, (
                        "the owner's Pi login changed during the run, by this run or the owner's "
                        "own Pi"
                    )
                    assert hashlib.sha256(login.read_bytes()).hexdigest() == login_digest, (
                        "the owner's Pi login content changed during the run"
                    )
                finally:
                    if repo is not None:
                        shutil.rmtree(repo, ignore_errors=True)
                    shutil.rmtree(tmux_directory, ignore_errors=True)


#: The staged-planning release whose Antigravity host takes a handoff asked for in chat.
_AGY_PLANNING_AT_LEAST = (7, 0, 0)
#: The weekly share under which no Antigravity turn is spent (agent-state Sub-plan 7).
_AGY_LEAST_LEFT = 0.1
_AGY_HOME = "agy-home"
_AGY_FOLDER = Path(".gemini") / "antigravity-cli"
_AGY_LOGIN = f"{_AGY_HOME}/{_AGY_FOLDER}/antigravity-oauth-token-unified"
_AGY_MODEL = "Gemini Hydrogen (Medium)"
_AGY_IN_CHAT = "and hand this over to a fresh session when Stage 1 is green."
#: The address of a local stand-in for the Gemini API. With it the whole drive is rehearsed with
#: no login and no quota: Antigravity runs in API-key mode against that address only.
_AGY_STAND_IN = "RA_AGY_STAND_IN"


def _run_agy_confined(request: pytest.FixtureRequest, *, rehearsed: bool) -> None:
    """Run this test again confined: on the owner's login and weekly quota, which is read before
    and after, or `rehearsed` on a stand-in, which needs neither."""
    if rehearsed:
        print(_run_confined(request, agent="Antigravity"))
        return
    login = Path.home() / _AGY_FOLDER / Path(_AGY_LOGIN).name
    if not login.is_file() or login.stat().st_size == 0:
        _blocked(f"Antigravity is not logged in (no {login})")
    login_before, before = _stat(login), share_left()
    if before < _AGY_LEAST_LEFT:
        _blocked(f"{before:.0%} is left of Antigravity's weekly limit")
    print(f"Quota before: {before:.2%}")
    try:
        print(_run_confined(request, logins=((login, _AGY_LOGIN),), agent="Antigravity"))
    finally:
        assert _stat(login) == login_before, (
            "the owner's Antigravity login changed during the run, by this run or by the "
            "owner's own Antigravity"
        )
        print(f"Quota after: {share_left():.2%}")


def _agy_prerequisites(config: pytest.Config) -> tuple[Path, Path]:
    """The real `agy` and the Antigravity planning plugin of `planning/`, or the gap."""
    if not _opted_in(config):
        pytest.skip("BLOCKED: native acceptance was not requested")
    for needed in ("tmux", "git", "bwrap", "agy"):
        if shutil.which(needed) is None:
            _blocked(f"executable_missing: {needed}")
    plugin = PLANNING / "plugins" / "antigravity" / "planning"
    version = str(json.loads((plugin / "plugin.json").read_text(encoding="utf-8"))["version"])
    if tuple(int(piece) for piece in version.split(".")[:3]) < _AGY_PLANNING_AT_LEAST:
        _blocked(f"the Antigravity planning plugin at {plugin} is {version}; 7.0.0+ is needed")
    return Path(str(shutil.which("agy"))).resolve(), plugin.resolve()


def _isolated_agy_home(
    root: Path, repo: Path, agy: Path, plugin: Path | None, agy_home: Path
) -> ProductionPaths:
    """`_isolated_home` for Antigravity, with `agy_home` as its HOME.

    The owner's login is the token file, bound read-only there by `_run_confined`; the two empty
    `-session` files beside it are what makes `agy` read it, and no session bus is reachable, so
    the keyring is never asked. What the owner answered on the first-run pages is copied. `TMPDIR`
    is a folder of its own, because `agy` writes a file under it without asking in any mode."""
    folder = agy_home / _AGY_FOLDER
    (folder / "cache").mkdir(mode=0o700, parents=True, exist_ok=True)
    (agy_home / ".gemini" / "config").mkdir(mode=0o700, parents=True, exist_ok=True)
    (agy_home / "tmp").mkdir(mode=0o700, exist_ok=True)
    shutil.copyfile(
        Path.home() / _AGY_FOLDER / "cache" / "onboarding.json",
        folder / "cache" / "onboarding.json",
    )
    (agy_home / ".gemini" / "antigravity-unified-session").touch(mode=0o600)
    (folder / f"{Path(_AGY_LOGIN).name}-session").touch(mode=0o600)
    stand_in = os.environ.get(_AGY_STAND_IN)
    settings = {"model": _AGY_MODEL} if stand_in is None else {"modelProvider": "gemini"}
    (folder / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    alone = {
        "HOME": str(agy_home),
        "TMPDIR": str(agy_home / "tmp"),
        "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent",
        **({} if stand_in is None else {"GEMINI_API_KEY": "none"}),
        **({} if stand_in is None else {"GOOGLE_GEMINI_BASE_URL": stand_in}),
    }
    paths = _isolated_home(
        root,
        repo,
        {
            "agy": "export "
            + " ".join(f"{name}={shlex.quote(value)}" for name, value in alone.items())
            + f'\nexport PATH={shlex.quote(str(root / ".local" / "bin"))}:"$PATH"\n'
            f'exec {shlex.quote(str(agy))} "$@"',
            "remote-agents": f'exec {shlex.quote(sys.executable)} -m remote_agents "$@"',
        },
    )
    install_agent_hooks(
        agy_home / ".gemini" / "config" / "hooks.json",
        executable=Path(sys.executable),
        activity_directory=paths.activity_directory,
        provider="agy",
    )
    if plugin is None:
        return paths
    installed = subprocess.run(
        [str(agy), "plugin", "install", str(plugin)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env={**os.environ, **alone},
        cwd=agy_home,
    )
    assert installed.returncode == 0, installed.stdout + installed.stderr
    vault = repo.parent / "vault"
    (vault / "Portfolio").mkdir(parents=True)
    (agy_home / ".claude").mkdir(parents=True, exist_ok=True)
    (agy_home / ".claude" / "portfolio-config.yaml").write_text(
        f"version: 1\nvault_dir: {json.dumps(str(vault))}\n", encoding="utf-8"
    )
    (agy_home / ".claude" / "projects-registry.yaml").write_text(
        "version: 1\nprojects: []\n", encoding="utf-8"
    )
    return paths


def _agy_did(agy_home: Path) -> list[str]:
    """What each conversation was told, ran and read, in order, and the tokens it took."""
    lines = []
    for log in sorted(
        (agy_home / _AGY_FOLDER / "brain").glob("*/.system_generated/logs/transcript_full.jsonl"),
        key=lambda path: path.stat().st_ctime_ns,
    ):
        lines.append(f"Antigravity conversation {log.parents[2].name}:")
        spent = dict.fromkeys(("input_tokens", "cache_read_tokens", "output_tokens"), 0)
        calls = 0
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
            with contextlib.suppress(ValueError):
                step = json.loads(line)
                if step.get("type") == "USER_INPUT":
                    lines.append(f"  told: {str(step.get('content'))[:400]!r}")
                if step.get("type") == "PLANNER_RESPONSE":
                    calls += 1
                    for name in spent:
                        spent[name] += int(step.get(name) or 0)
                for call in step.get("tool_calls") or []:
                    said = json.dumps(call.get("args"), ensure_ascii=False)
                    lines.append(f"  {call.get('name')}: {said[:600]}")
        lines.append(f"  answers {calls}, {spent}")
    return lines


@pytest.mark.live_acceptance
async def test_agy_rollover_live(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BL-202: a real Antigravity takes the plan to its gate, where the handoff asked for in chat
    (BL-SP-090) is published, and the service starts the successor with no press. Confined as the
    Grok case is, with the owner's login bound read-only (DEC-145) and its stat compared after.
    Real turns on the owner's weekly quota, unless `RA_AGY_STAND_IN` names a stand-in."""
    agy, plugin = _agy_prerequisites(request.config)
    rehearsed = _AGY_STAND_IN in os.environ
    if os.environ.get(_CONFINED) != "1":
        _run_agy_confined(request, rehearsed=rehearsed)
        return
    _assert_confined()
    scratch = os.environ["TMPDIR"]
    agy_home = Path(os.environ[_CONFINED_ROOT]) / _AGY_HOME
    tmux_directory: Path | None = None
    repo_parent: Path | None = None
    connection = None
    periodic: list[asyncio.Task] = []
    owners_before = _owner_fingerprint()
    try:
        tmux_directory = Path(tempfile.mkdtemp(prefix="ra-roll-", dir=scratch))
        monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
        socket = tmux_directory / f"tmux-{os.getuid()}" / "remote-agents"
        repo_parent = Path(tempfile.mkdtemp(prefix="ra-rag-", dir=scratch))
        repo = _fixture_repository(repo_parent)
        home = tmp_path / "home"
        home.mkdir(mode=0o700)
        paths = _isolated_agy_home(home, repo, agy, plugin, agy_home)
        config = load_config(paths.config_path)
        connection = open_database(paths.database_path, migrations=MIGRATIONS)
        await _drive(
            _compose(config, connection, paths, agy_home=agy_home),
            repo,
            periodic,
            ProfileId("agy"),
            "/executing-plans",
            socket,
            permissions=PermissionPreset.FULL_ACCESS,
            trust_successor=True,
            in_chat=_AGY_IN_CHAT,
            # The one real run is not repeated, so a slow model is not taken for a failure.
            deadline=20 * 60,
        )
        assert (repo / "stage-1.txt").read_text(encoding="utf-8").strip() == "done"
        assert _owner_fingerprint() == owners_before, (
            "the run changed the owner's project registry, Portfolio roll-ups or root reports"
        )
    finally:
        try:
            for task in periodic:
                task.cancel()
            await asyncio.gather(*periodic, return_exceptions=True)
            if tmux_directory is not None:
                _kill_server(tmux_directory / f"tmux-{os.getuid()}" / "remote-agents")
            if connection is not None:
                connection.close()
            print("\n".join(_agy_did(agy_home)))
        finally:
            try:
                left = _stop_processes_under(agy_home)
                assert not left, f"processes of the Antigravity home outlived the run: {left}"
            finally:
                for made in (repo_parent, tmux_directory):
                    if made is not None:
                        shutil.rmtree(made, ignore_errors=True)


#: Set in the inner run of `test_opencode_rollover_live`, which `_run_confined` starts.
_CONFINED = "RA_OPENCODE_LIVE_CONFINED"
#: The inner run's writable root, where `_run_confined` put the login placeholders.
_CONFINED_ROOT = "RA_LIVE_CONFINED_ROOT"


def _run_confined(
    request: pytest.FixtureRequest,
    *,
    logins: tuple[tuple[Path, str], ...] = (),
    agent: str = "OpenCode",
) -> str:
    """Run this test again inside bwrap: the host read-only, only a private scratch root
    writable, and no PID namespace, so the supervisor's own `opencode serve` is the process it
    launched and answers with that pid. A model in this run can write nothing of the owner's,
    as in the Claude and Codex cases. What the inner run leaves is stopped here, by its root.

    `logins` are the owner's login files, each bound read-only over an empty placeholder at a
    path under the root (DEC-145); the inner run finds the root as `_CONFINED_ROOT`."""
    bwrap = shutil.which("bwrap")
    if bwrap is None:
        _blocked(f"read-only confinement of the {agent} run requires Linux bwrap")
    root = Path(tempfile.mkdtemp(prefix="ra-ocl-", dir="/tmp")).resolve()
    (root / "tmp").mkdir(mode=0o700)
    binds: list[str] = []
    for source, relative in logins:
        placeholder = root / relative
        placeholder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        placeholder.touch(mode=0o600)
        binds += ["--ro-bind", str(source), str(placeholder)]
    command = [
        bwrap,
        "--ro-bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--bind",
        str(root),
        str(root),
        *binds,
        "--setenv",
        "TMPDIR",
        str(root / "tmp"),
        "--setenv",
        _CONFINED_ROOT,
        str(root),
        "--setenv",
        _CONFINED,
        "1",
        "--setenv",
        "PYTHONDONTWRITEBYTECODE",
        "1",
        "--die-with-parent",
        "--",
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-s",
        "-p",
        "no:cacheprovider",
        "--basetemp",
        str(root / "pytest"),
        # A hang prints every thread's stack into the kept log instead of waiting out the cap.
        "-o",
        "faulthandler_timeout=1500",
        "-m",
        "live_acceptance",
        request.node.nodeid,
    ]
    # Kept outside the root, which is removed below: a run cut off by the timeout still says
    # what it printed, and what every pane of its tmux server last showed. Removed on a pass;
    # a failure keeps it (0600, named in the failure), and it holds pane output, so delete it
    # once read.
    descriptor, name = tempfile.mkstemp(prefix="ra-confined-", suffix=".log", dir="/tmp")
    os.close(descriptor)
    log = Path(name)
    try:
        with log.open("w", encoding="utf-8") as out:
            try:
                completed = subprocess.run(
                    command,
                    cwd=request.config.rootpath,
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    text=True,
                    timeout=2400,
                    check=False,
                )
                returncode = completed.returncode
            except subprocess.TimeoutExpired:
                returncode = None
                for socket in root.glob("tmp/*/tmux-*/remote-agents"):
                    panes = subprocess.run(
                        ["tmux", "-S", str(socket), "list-panes", "-a", "-F", "#{pane_id}"],
                        capture_output=True,
                        text=True,
                        timeout=_GIT_SECONDS,
                        check=False,
                    ).stdout.split()
                    for pane in panes:
                        shown = subprocess.run(
                            ["tmux", "-S", str(socket), "capture-pane", "-p", "-t", pane],
                            capture_output=True,
                            text=True,
                            timeout=_GIT_SECONDS,
                            check=False,
                        ).stdout
                        out.write(f"\n--- pane {pane} at the timeout ---\n{shown}")
        output = log.read_text(encoding="utf-8", errors="replace")
    finally:
        for socket in root.glob("tmp/*/tmux-*/remote-agents"):
            _kill_server(socket)
        left = _stop_processes_under(root, prefix=True)
        shutil.rmtree(root, ignore_errors=True)
    assert not left, f"processes of the confined run outlived it: {left}"
    assert returncode is not None, (
        f"the confined {agent} run did not finish in 40 minutes (log {log}):\n" + output[-8000:]
    )
    # The failure itself first: the inner run's captured logs, printed after it, can fill any
    # tail with one loop's repeated line.
    failure = output
    if "\n_" in failure:
        failure = failure[failure.index("\n_") :]
    for marker in ("- Captured stdout", "- Captured stderr", "- Captured log"):
        if marker in failure:
            failure = failure[: failure.index(marker)]
    assert returncode == 0, (
        f"the confined {agent} run failed (log {log}):\n"
        + failure[:16000]
        + "\n...\n"
        + output[-3000:]
    )
    log.unlink()
    return output


def _assert_confined() -> None:
    """The inner run proves its confinement before it spends a model turn."""
    try:
        made = tempfile.mkstemp(dir=Path.home())
    except OSError:
        return
    os.close(made[0])
    os.unlink(made[1])
    pytest.fail("the live run is not confined: the owner's home is writable", pytrace=False)


def _kill_server(socket: Path) -> None:
    """Kill this run's tmux server by its explicit socket path, never `-L`: this server and
    nothing else, whatever `TMUX_TMPDIR` says by now. Never raises, so a hung tmux cannot skip
    the teardown after it."""
    with contextlib.suppress(subprocess.SubprocessError, OSError):
        subprocess.run(
            ["tmux", "-S", str(socket), "kill-server"],
            capture_output=True,
            timeout=_GIT_SECONDS,
            check=False,
        )


def _stat(path: Path) -> tuple[int, int, int]:
    """Inode, size and mtime: enough to see a file rewritten in place or replaced."""
    found = path.stat()
    return found.st_ino, found.st_size, found.st_mtime_ns


def _owner_fingerprint() -> dict[str, tuple[int, int]]:
    """Size and mtime of the owner's registers the planning skills know (the project registry
    and the vault's Portfolio roll-ups), and of every root report a drill could write under the
    owner's `HOME`: one naming a folder in a temporary tree, where every drill's repository is
    made. A root report naming one of the owner's own projects is a live session's, not this
    drill's. Recorded paths and temporary trees are compared resolved, so `/var/folders` and
    `/private/var/folders` (or a `TMPDIR` set beside `/tmp`) still match. Only a regular file of
    at most 4096 bytes is read. A file absent on this host is simply not listed.

    Was: every root report in the owner's activity directory. Another live session on this host
    records its project's root there while a drill runs, and failed a drill that wrote nothing
    (2026-12-26, OD-10, Rule wrong-check)."""
    watched = [Path.home() / ".claude" / "projects-registry.yaml"]
    portfolio = Path(os.environ.get("REMOTE_AGENTS_LIVE_VAULT", "/home/user/vault")) / "Portfolio"
    if portfolio.is_dir():
        watched.extend(sorted(portfolio.glob("*.md")))
    with contextlib.suppress(Exception):
        roots = ProductionPaths.for_home(Path.home()).activity_directory / "roots"
        temporary = (Path(tempfile.gettempdir()).resolve(), Path("/tmp").resolve())
        for path in sorted(roots.iterdir()):
            try:
                details = path.lstat()
                if not stat.S_ISREG(details.st_mode) or details.st_size > 4096:
                    continue
                recorded = Path(os.fsdecode(path.read_bytes()).strip()).resolve()
            except (OSError, ValueError):
                continue
            if any(recorded.is_relative_to(root) for root in temporary):
                watched.append(path)
    return {
        str(path): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in watched
        if path.is_file()
    }


class _Harness:
    """The service's own composition minus Telegram, and what the test reads beside it."""

    def __init__(
        self, backend, terminal, composition: ServiceComposition, projects, notices, binder
    ) -> None:
        self.backend = backend
        self.terminal = terminal
        self.composition = composition
        self.projects = projects
        #: The failure notices the pass handed on -- what the bot would have told the owner.
        self.notices: list[RolloverReport] = notices
        self.seen: set[tuple[str, str, str]] = set()
        self.binder = binder
        #: Every Codex daemon seen during the run: a count at the end misses one that had died.
        self.daemons: set[int] = set()


def _compose(
    config,
    connection,
    paths: ProductionPaths,
    *,
    apply_presets_in: Path | None = None,
    applier_tries: list[str] | None = None,
    note_rollable: frozenset[ProfileId] = frozenset(),
    pi_home: Path | None = None,
    agy_home: Path | None = None,
) -> _Harness:
    """`_private_boundary`'s wiring of everything the rollover needs, with no bot boundary.

    `apply_presets_in`, a drill's `CODEX_HOME`, adds `serve`'s permission pass to the rollover's
    readiness, so a successor is typed its template only under its applied preset, as in
    production. Its applier reaches that home's daemon through the drill's wrapper
    (`_ThroughWrapper`), not the owner's; each step lands in `applier_tries`."""
    projects = ProjectCatalogueProvider(config.registry_path)
    descriptors = provider_descriptors(
        claude_context_window=(
            config.claude_context_window if config.claude_context_window_stated else None
        ),
        claude_context_window_stated=config.claude_context_window_stated,
        claude_limits_path=paths.claude_limits_path,
        limits_switch_for=limits_switch_from_config(config.path or paths.config_path),
        claude_home=paths.home,
        cursor_home=paths.home,
        pi_home=pi_home,
        agy_home=agy_home,
    )
    if apply_presets_in is not None:
        applier = CodexThreadPermissions(
            _ThroughWrapper(
                paths.home / ".local" / "bin" / "codex",
                [] if applier_tries is None else applier_tries,
                apply_presets_in,
            ),
            home=apply_presets_in,
        )
        descriptors = tuple(
            descriptor
            if descriptor.thread_permissions is None
            else replace(descriptor, thread_permissions=applier)
            for descriptor in descriptors
        )
    projects.refresh()
    # As `_private_boundary`: without the folder bindings every destination is refused.
    worktrees = worktree_parts(connection)
    runtime = _local_runtime(
        config,
        paths,
        projects.paths,
        descriptors,
        folder_for=SessionFolders(projects.paths, worktrees.store, worktrees.folders).folder_for,
        # As `compose_backend` wires it: without it a pane of a profile that runs several
        # programs reads as unverified, and is given no keys at all (BL-151).
        generation_of=SQLiteCliGenerations(connection).generation_of,
    )
    store = SQLiteSessionStore(connection)
    locks = SessionLocks()
    backend = compose_backend(
        config,
        connection,
        paths,
        projects=projects,
        runtime=runtime,
        store=store,
        locks=locks,
        worktrees=worktrees,
    )
    notices: list[RolloverReport] = []

    async def notify(report: RolloverReport) -> None:
        notices.append(report)

    thread_binder = build_thread_binder(
        connection=connection,
        store=store,
        terminal=runtime.terminal,
        descriptors=descriptors,
        activity_directory=paths.activity_directory,
    )
    permission_apply = (
        build_permission_apply_pass(
            connection=connection,
            store=store,
            descriptors=descriptors,
            activity_directory=paths.activity_directory,
            binder=thread_binder,
        )
        if apply_presets_in is not None
        else None
    )
    rollover_pass = build_rollover_pass(
        connection=connection,
        sessions=backend.sessions,
        terminal=runtime.terminal,
        binder=thread_binder,
        ready=None if permission_apply is None else permission_apply.wait_ready,
        enabled=backend.auto_rollover.read,
        project_paths=projects.paths,
        adopt_templates=adopt_templates(),
        note_rollable=note_rollable,
        notify=notify,
        worktrees=worktrees.store,
        folders=worktrees.folders,
    )
    composition = ServiceComposition(
        channels_over(None),  # no bot boundary: see the module docstring
        runtime.terminal,
        ReconciliationService(store, confirm_ready=runtime.terminal.confirm_ready, locks=locks),
        rollover_pass=rollover_pass,
        thread_binder=thread_binder,
    )
    return _Harness(backend, runtime.terminal, composition, projects, notices, thread_binder)


async def _drive(
    harness: _Harness,
    repo: Path,
    periodic: list[asyncio.Task],
    profile: ProfileId,
    executor: str,
    socket: Path,
    *,
    permissions: PermissionPreset | None = None,
    program: CliGeneration | None = None,
    trust_successor: bool = False,
    in_chat: str | None = None,
    deadline: float = _DEADLINE,
) -> None:
    """Rollover now on a `profile` session executing the fixture plan through `executor`, the
    plugin's own spelling of its executing-plans skill on that agent. `socket` is this run's
    tmux server.

    `program` is the program the profile's alias must be read to run, for one that runs several
    (Grok behind `cursor-agent`): the rollover is keyed by it, and the predecessor must be bound
    to it before Rollover now is pressed. With `trust_successor`, a successor the pass holds on
    its folder-trust question is answered as the owner's trust button answers it. With `in_chat`,
    nothing is pressed: those words follow the plan's path in the message, and no request is
    written."""
    backend = harness.backend
    sessions = backend.sessions
    assert controls_key(str(profile), program) in {str(key) for key in profiles_that_roll_over()}
    project_id = next((pid for pid, path in harness.projects.paths.items() if path == repo), None)
    assert project_id is not None, f"the fixture repository is not in the catalogue: {repo}"
    root = handoff_root(repo)
    assert root == repo, f"the handoff root is {root}, not the fixture repository"

    # The service's two loops this proof needs, on `serve`'s own functions and clocks.
    periodic.append(
        asyncio.create_task(_roll_over_periodically(harness.composition, _ROLLOVER_POLL_SECONDS))
    )
    periodic.append(
        asyncio.create_task(
            _reconcile_periodically(harness.composition, _RECONCILE_INTERVAL_SECONDS)
        )
    )
    periodic.append(
        asyncio.create_task(
            _bind_threads_periodically(harness.composition, _THREAD_BINDING_POLL_SECONDS)
        )
    )

    launched = await sessions.launch(
        LaunchCommand(
            project_id,
            profile,
            _key("rollover-predecessor"),
            "rollover-live",
            permissions=permissions,
        )
    )
    predecessor = launched.record.session_id
    if launched.record.state is SessionState.UNTRUSTED:
        await _answer_trust(harness, predecessor)
    record = await _until_running(harness, predecessor)
    if program is not None:
        # Bound by the service's own reader of the pane's process, at launch or on a
        # reconciliation pass: until then the pane is unverified and nothing rolls it over.
        started = time.monotonic()
        while record.cli_generation != program:
            assert time.monotonic() - started < _STARTUP_SECONDS, await _diagnosis(
                harness, repo, predecessor, f"the predecessor was never read to run {program}"
            )
            await asyncio.sleep(_POLL_SECONDS)
            record = next(r for r in await sessions.list_sessions() if r.session_id == predecessor)
    # Before the plan's first turn: the pass cannot type into a turn, and the handoff in that turn
    # would refuse.
    assert await harness.binder.wait_bound(predecessor, profile), await _diagnosis(
        harness, repo, predecessor, "the predecessor never bound its thread"
    )

    envelopes = FileHandoffEnvelopes()
    if in_chat is None:
        # Rollover now, through the call both surfaces make.
        said = await backend.rollovers.press(ROLLOVER, record, backend.auto_rollover)
        assert said == rollover_outcome(ROLLOVER, done=True), said
        opened = await backend.rollovers.open_for(predecessor)
        assert opened is not None and opened.state is RolloverState.REQUESTED, opened

        # The pass writes the request on its own tick; the plan starts only once it is there, so
        # the Stage 1 gate is certain to read it.
        started = time.monotonic()
        while envelopes.requested(root) != str(predecessor):
            assert time.monotonic() - started < _REQUEST_SECONDS, await _diagnosis(
                harness, repo, predecessor, "the pass never wrote the owner's request"
            )
            await asyncio.sleep(_POLL_SECONDS)

    words = "" if in_chat is None else f" {in_chat}"
    await _type(harness, predecessor, f"{executor} {repo / _PLAN}{words}")
    if in_chat is not None:
        assert envelopes.requested(root) is None, "a request was written, but nothing was pressed"

    started = time.monotonic()
    rollover = None
    while time.monotonic() - started < deadline:
        for envelope in envelopes.events(root):
            harness.seen.add(
                (envelope.event.value, envelope.handoff_id, envelope.managed_session_id)
            )
        if _CODEX_HOME is not None:
            harness.daemons |= managed_daemons(_CODEX_HOME)
        rollover = await backend.rollovers.latest_for(predecessor)
        if rollover is not None and rollover.state in TERMINAL:
            break
        if trust_successor and rollover is not None and rollover.successor_session_id:
            # The same re-read the surfaces' lists make: a trust question drawn after the
            # launch reports the pane up is learned only there.
            successor = rollover.successor_session_id
            for item in await sessions.refresh_readiness():
                if item.session_id == successor and item.state is SessionState.UNTRUSTED:
                    await _answer_trust(harness, successor)
        await asyncio.sleep(_POLL_SECONDS)

    # 1. A COMPLETED rollover row.
    assert rollover is not None and rollover.state is RolloverState.COMPLETED, await _diagnosis(
        harness, repo, predecessor, f"the rollover did not complete within {deadline} s"
    )
    successor = rollover.successor_session_id
    assert successor is not None and rollover.handoff_id is not None, rollover

    # 2. The successor's `accepted` was written: the pass's own record of reading it from this
    # successor, and the one-shot claim `accept` leaves behind (see the module docstring).
    history = await backend.rollovers.events(rollover.id)
    assert any(
        event.from_state is RolloverState.ADOPTING
        and event.to_state is RolloverState.SUCCESSOR_ACCEPTED
        for event in history
    ), await _diagnosis(harness, repo, predecessor, "no SUCCESSOR_ACCEPTED move in the history")
    claim = root / ".claude" / "handoffs" / f".{rollover.handoff_id}.claim"
    assert claim.is_file(), await _diagnosis(
        harness, repo, predecessor, f"no accept claim at {claim}"
    )

    # 3. The predecessor ENDED -- by the pass's own graceful stop, not on its own.
    records = {item.session_id: item for item in await sessions.list_sessions()}
    assert records[predecessor].state is SessionState.ENDED, await _diagnosis(
        harness, repo, predecessor, f"the predecessor is {records[predecessor].state}"
    )
    stopped_by_the_pass = [
        event
        for event in history
        if event.from_state is RolloverState.PREDECESSOR_STOPPING
        and event.to_state is RolloverState.COMPLETED
        and event.detail != "the predecessor had already stopped"
    ]
    assert stopped_by_the_pass, await _diagnosis(
        harness, repo, predecessor, "the predecessor ended on its own, not by the pass's stop"
    )

    # 4. Its tmux session is gone -- asked of this run's server, which must answer, so a dead
    # server cannot pass for a stopped pane.
    listing = subprocess.run(
        ["tmux", "-S", str(socket), "list-sessions", "-F", "#{session_name}"],
        capture_output=True,
        text=True,
        timeout=_GIT_SECONDS,
        check=False,
    )
    assert listing.returncode == 0, f"this run's tmux server did not answer: {listing.stderr}"
    assert f"ra-{predecessor}" not in listing.stdout.split(), listing.stdout

    # 5. Its row says which session it continued as, as both surfaces draw it.
    marks = await rollover_marks(backend.rollovers, records.values(), sessions=sessions)
    note = rollover_note(marks[str(predecessor)]) if str(predecessor) in marks else None
    expected = f"continued as #{records[successor].display.sequence}"
    assert note is not None and expected in note.split(" · "), f"{note!r} does not say {expected!r}"


async def _answer_trust(harness: _Harness, session_id: SessionId) -> None:
    """Trust the folder through the product's own answer, pressed again while it is unanswered.

    The answer confirms only once the cursor is seen on "Yes" (`TmuxTerminal.answer_trust`).
    Claude draws the dialog, then resets it while it starts (probed 2026-10-05): keys sent to
    the first copy are lost, so a first press can come back pressed with the question still
    up. An owner would press again; so does this, a second apart, until the question is gone,
    within the startup bound.
    """
    started = time.monotonic()
    while True:
        answer = await harness.backend.sessions.answer_trust(
            AnswerTrustCommand(session_id, _key("rollover-trust"))
        )
        if answer.observed is not TrustState.AWAITING:
            return
        assert time.monotonic() - started < _STARTUP_SECONDS, await _diagnosis(
            harness, None, session_id, "the trust question was never answered"
        )
        await asyncio.sleep(1.0)


async def _until_running(harness: _Harness, session_id: SessionId):
    """The record once it is RUNNING; a trust answer is learned through `refresh_readiness`,
    the same re-read the surfaces' lists make."""
    started = time.monotonic()
    while True:
        records = await harness.backend.sessions.refresh_readiness()
        record = next(item for item in records if item.session_id == session_id)
        screen = await harness.terminal.capture(session_id)
        if "Hooks need review" in screen:
            await answer_hook_review(harness.terminal, session_id, screen)
            await asyncio.sleep(1.0)
            continue
        if "Choose the text style that looks best with your terminal" in screen:
            pytest.fail("BLOCKED: private Claude onboarding is not complete", pytrace=False)
        if record.state is SessionState.RUNNING:
            return record
        assert time.monotonic() - started < _STARTUP_SECONDS, await _diagnosis(
            harness, None, session_id, f"the predecessor is {record.state}, not running"
        )
        if record.state is SessionState.UNTRUSTED:
            # Grok draws its trust question after the launch reports the pane up, so it is
            # learned here, on the re-read; answered as the owner's button answers it.
            await _answer_trust(harness, session_id)
            continue
        await asyncio.sleep(_POLL_SECONDS)


async def _type(harness: _Harness, session_id: SessionId, text: str) -> None:
    """Type `text` through the guarded send, waiting out a still-booting agent as the pass's
    own template send does."""
    booting = {DeliveryVerdict.WAIT, DeliveryVerdict.NOT_RUNNING, DeliveryVerdict.UNRECOGNISED}
    started = time.monotonic()
    while True:
        verdict = delivery_verdict(await harness.terminal.send_prompt(session_id, text))
        if verdict is DeliveryVerdict.SENT:
            return
        assert verdict in booting and time.monotonic() - started < _STARTUP_SECONDS, (
            await _diagnosis(harness, None, session_id, f"the plan command was {verdict}")
        )
        await asyncio.sleep(_POLL_SECONDS)


#: The running Codex case's own home, whose rollout says what the agent's scripts answered. A
#: failed drill removes it, so the diagnosis reads it first.
_CODEX_HOME: Path | None = None


def _codex_commands() -> list[str]:
    """Each rollout line naming a boundary check, the identity verb or a request."""
    if _CODEX_HOME is None:
        return []
    found = []
    for rollout in sorted(_CODEX_HOME.rglob("rollout-*.jsonl")):
        for line in rollout.read_text(errors="replace").splitlines():
            if any(word in line for word in ("verdict=", "context-usage", "session-id")):
                found.append("  codex: " + line[:400])
    return found[-30:]


async def _diagnosis(
    harness: _Harness, repo: Path | None, predecessor: SessionId, headline: str
) -> str:
    """Everything a failed live run leaves to read: the rollover, its history, the failure
    notices, the envelopes seen, the sessions and the end of each pane."""
    lines = [headline]
    lines.extend(_codex_commands())
    with contextlib.suppress(Exception):
        title = await harness.terminal._gateway.pane_title(predecessor)
        lines.append(f"predecessor idle: {await harness.terminal.pane_idle(predecessor)} {title!r}")
    with contextlib.suppress(Exception):
        rollover = await harness.backend.rollovers.latest_for(predecessor)
        lines.append(f"rollover: {rollover}")
        if rollover is not None:
            for event in await harness.backend.rollovers.events(rollover.id):
                lines.append(
                    f"  {event.from_state} -> {event.to_state}"
                    f" code={event.failure_code} detail={event.detail}"
                )
    lines.append(f"notices: {[report.rollover.failure_code for report in harness.notices]}")
    lines.append(f"envelopes seen: {sorted(harness.seen)}")
    if repo is not None:
        handoffs = repo / ".claude" / "handoffs"
        names = sorted(p.name for p in handoffs.iterdir()) if handoffs.is_dir() else []
        lines.append(f"handoff directory: {names}")
    with contextlib.suppress(Exception):
        for record in await harness.backend.sessions.list_sessions():
            lines.append(f"session {record.session_id} #{record.display.sequence}: {record.state}")
            with contextlib.suppress(Exception):
                tail = (await harness.terminal.capture(record.session_id)).splitlines()[-25:]
                lines.extend(f"  | {line}" for line in tail)
    return "\n".join(lines)


@pytest.mark.live_acceptance
@pytest.mark.parametrize("profile", ["claude", "codex"])
async def test_native_destination_adoption_waits_for_trust_and_preserves_saved_preset(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    """Real provider adoption at another registered project; source work is synthetic.

    The parent publishes a genuine built-writer handoff for an owned native idle
    predecessor. This measures destination trust/adoption and persisted routing,
    separately from the native tool-shell identity drill and five-project source matrix.
    """
    if not _opted_in(request.config):
        pytest.skip("BLOCKED: native acceptance was not requested")
    if profile == "codex":
        executable = _codex_prerequisites(request.config)
        planning = None
    else:
        executable, planning = _prerequisites(request.config)
    # BL-144 (Sub-plan 1 Task 3.2): withhold the source grant and run under Approve for me, the
    # preset the backlog entry is about; the drill may pass or fail, its record is the product.
    withhold = profile == "codex" and os.environ.get("RA_DRILL_WITHHOLD_SOURCE_GRANT") == "1"
    journey = WriterJourney(tmp_path, PLANNING, profile)
    # Give the native successor a complete, executable fixture plan, with external records.
    target_text = (_FIXTURES / "fixture-plan.md").read_text()
    target_text = target_text.replace(
        "Date: 2026-10-05\n",
        (
            "Date: 2026-10-05\nMaster: ./journey-master-plan.md\n"
            f"Execution root: `{journey.destination}`\nExecution branch: `feature`\n"
        ),
    )
    journey.target_plan.write_text(target_text)
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    tmux_directory = Path(tempfile.mkdtemp(prefix="ra-dest-", dir="/tmp"))
    monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
    socket = tmux_directory / f"tmux-{os.getuid()}" / "remote-agents"
    codex_home = None
    connection = None
    applier_tries: list[str] = []
    try:
        if profile == "codex":
            codex_home = short_codex_home()
            paths = _isolated_codex_home(
                home, journey.source, executable, codex_home, grant_source=not withhold
            )
        else:
            command = claude_command(executable, home, tmp_path)
            paths = _isolated_home(
                home,
                journey.source,
                {
                    "claude": (
                        f"exec {shlex.join(command)} --add-dir {shlex.quote(str(planning))} "
                        f'--plugin-dir {shlex.quote(str(planning))} "$@"'
                    ),
                    "remote-agents": f'exec {shlex.quote(sys.executable)} -m remote_agents "$@"',
                },
            )
        registry = yaml.safe_load((home / "registry.yaml").read_text())
        registry["projects"].append(
            {
                "path": str(journey.destination),
                "name": "destination",
                "area": "live",
                "enabled": True,
                "added": str(date.today()),
            }
        )
        (home / "registry.yaml").write_text(yaml.safe_dump(registry))
        config = load_config(paths.config_path)
        connection = open_database(paths.database_path, migrations=MIGRATIONS)
        # BL-144: as `serve` does, so the successor's turn runs under Approve for me.
        harness = _compose(
            config,
            connection,
            paths,
            apply_presets_in=codex_home if withhold else None,
            applier_tries=applier_tries,
        )
        sessions = harness.backend.sessions
        # The source is a native idle pane; its completed plan work is synthetic fixture metadata.
        project_id = next(
            pid for pid, path in harness.projects.paths.items() if path == journey.source
        )
        launched = await sessions.launch(
            LaunchCommand(
                project_id,
                ProfileId(profile),
                _key("native-source"),
                # A preset that shares the daemon, so "one daemon" means something here too.
                permissions=(
                    (
                        PermissionPreset.APPROVE_FOR_ME
                        if withhold
                        else PermissionPreset.PROVIDER_DEFAULT
                    )
                    if profile == "codex"
                    else None
                ),
            )
        )
        predecessor = launched.record.session_id
        if launched.record.state is SessionState.UNTRUSTED:
            await _answer_trust(harness, predecessor)
        record = await _until_running(harness, predecessor)
        preset = await sessions.permission_preset(predecessor)
        journey.predecessor = str(predecessor)
        journey.state(journey.destination, journey.target_plan)
        journey.run()
        rollover_pass = harness.composition.rollover_pass
        assert rollover_pass is not None
        # As `serve` does: a look that finds the pane busy waits for a later pass.
        started = time.monotonic()
        while True:
            await rollover_pass.run_once()
            row = await harness.backend.rollovers.latest_for(predecessor)
            if (
                row is None
                or row.state is not RolloverState.HANDOFF_READY
                or time.monotonic() - started > 120
            ):
                break
            await asyncio.sleep(_POLL_SECONDS)
        assert row is not None and row.state is RolloverState.SUCCESSOR_STARTING, await _diagnosis(
            harness,
            journey.source,
            predecessor,
            "BLOCKED: native destination did not present a folder trust hold",
        )
        successor = row.successor_session_id
        assert successor is not None
        assert (await SQLiteSessionStore(connection).get(predecessor)) == record
        assert not list((journey.source / ".claude/handoffs").glob("*.accepted.json"))
        # A retry while trust is unanswered must keep the same successor and source alive.
        await rollover_pass.run_once()
        assert (
            await harness.backend.rollovers.latest_for(predecessor)
        ).successor_session_id == successor
        assert len(await sessions.list_sessions()) == 2
        await _answer_trust(harness, successor)
        started = time.monotonic()
        while time.monotonic() - started < _DEADLINE:
            await sessions.refresh_readiness()
            await rollover_pass.run_once()
            if codex_home is not None:
                harness.daemons |= managed_daemons(codex_home)
            row = await harness.backend.rollovers.latest_for(predecessor)
            if row.state in TERMINAL:
                break
            await asyncio.sleep(_POLL_SECONDS)
        assert row.state is RolloverState.COMPLETED, await _diagnosis(
            harness, journey.source, predecessor, "native destination adoption failed"
        )
        if codex_home is not None:
            assert len(harness.daemons) == 1, f"more than one daemon ran: {harness.daemons}"
        destination_id = next(
            pid for pid, path in harness.projects.paths.items() if path == journey.destination
        )
        records = {item.session_id: item for item in await sessions.list_sessions()}
        assert records[successor].project_id == destination_id
        assert records[predecessor].state is SessionState.ENDED
        assert row.target.destination.root == journey.destination
        assert row.target.destination.branch == "feature"
        assert row.target.destination.plan == str(journey.target_plan)
        assert row.target.destination.locator == "Task 1.1"
        assert await sessions.permission_preset(successor) is preset
        assert len(records) == 2
        history = await harness.backend.rollovers.events(row.id)
        accepted = next(
            n
            for n, event in enumerate(history)
            if event.to_state is RolloverState.SUCCESSOR_ACCEPTED
        )
        stopped = next(
            n
            for n, event in enumerate(history)
            if event.to_state is RolloverState.PREDECESSOR_STOPPING
        )
        assert accepted < stopped
        listing = subprocess.run(
            ["tmux", "-S", str(socket), "list-panes", "-a", "-F", "#{pane_current_path}"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert listing.returncode == 0 and str(journey.destination) in listing.stdout.splitlines()
    finally:
        _kill_server(socket)
        if connection is not None:
            connection.close()
        if codex_home is not None:
            if withhold:
                # Keep the rollouts: they say whether the acceptance write ran in the sandbox,
                # was escalated, or was refused.
                kept = tmp_path / "bl-144-rollouts"
                with contextlib.suppress(OSError):
                    shutil.copytree(codex_home / "sessions", kept)
                print(f"BL-144 rollouts kept at {kept}")
                print("BL-144 applier steps:", *applier_tries, sep="\n  ")
            retire_codex_home(codex_home)
        shutil.rmtree(tmux_directory, ignore_errors=True)


@dataclass(frozen=True, slots=True)
class _CodexService:
    """The composed service for one real Codex, its whole operator home outside `/tmp`."""

    harness: _Harness
    paths: ProductionPaths
    repo: Path
    socket: Path
    codex_home: Path


@dataclass(frozen=True, slots=True)
class _ObservedFolderCatalogueProtocol:
    """Record only actual private list-request cwd and counts; delegate without mutation."""

    protocol: object
    record: object

    async def request(self, method, params):
        payload = await self.protocol.request(method, params)
        if method == "thread/list":
            rows = payload.get("data")
            self.record(
                "catalogue_query",
                cwd=params.get("cwd"),
                row_count=len(rows) if isinstance(rows, list) else None,
                has_next_cursor=bool(payload.get("nextCursor")),
            )
        return payload

    async def close(self):
        await self.protocol.close()


@asynccontextmanager
async def _private_codex_catalogues(monkeypatch, paths, observer=None):
    """Use the pane's isolated executable for every catalogue, including recomposition.

    Production resolves `codex` through its own process PATH. The test runner has a
    different PATH from its private panes; an unqualified app-server would read the
    owner's home instead. Keep real protocol/catalogue behavior, and close every owned
    client before the fixture's daemon and home are retired, even on a failed assertion.
    """
    async with AsyncExitStack() as cleanup:
        clients = []

        def client():
            protocol = JsonRpcProcess((str(paths.home / ".local/bin/codex"), "app-server"))
            instance = CodexAppServerClient(
                _ObservedFolderCatalogueProtocol(protocol, observer) if observer else protocol
            )
            clients.append(instance)
            cleanup.push_async_callback(instance.aclose)
            return instance

        with monkeypatch.context() as patch:
            patch.setattr(codex_provider, "CodexAppServerClient", client)
            yield clients


@asynccontextmanager
async def _codex_service(
    config: pytest.Config, monkeypatch: pytest.MonkeyPatch, *, catalogue_observer=None
) -> AsyncIterator[_CodexService]:
    """Everything a binding case needs, and all of it gone afterwards. Spends no model turn."""
    codex = _codex_prerequisites(config)
    login = owner_codex_login()
    login_before = _stat(login)
    cache = Path.home() / ".cache"
    cache.mkdir(mode=0o700, exist_ok=True)
    # Under the owner's real home, where Codex's sandbox does not name it, as the real one is.
    root = Path(tempfile.mkdtemp(prefix="ra-bind-", dir=cache)).resolve()
    tmux_directory = Path(tempfile.mkdtemp(prefix="ra-bnd-", dir="/tmp"))
    repo_parent = Path(tempfile.mkdtemp(prefix="ra-bnr-", dir="/tmp"))
    monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
    socket = tmux_directory / f"tmux-{os.getuid()}" / "remote-agents"
    codex_home = short_codex_home()
    connection = None
    try:
        repo = _fixture_repository(repo_parent)
        paths = _isolated_codex_home(root / "home", repo, codex, codex_home)
        loaded = load_config(paths.config_path)
        connection = open_database(paths.database_path, migrations=MIGRATIONS)
        async with _private_codex_catalogues(monkeypatch, paths, catalogue_observer):
            yield _CodexService(
                _compose(loaded, connection, paths), paths, repo, socket, codex_home
            )
            assert (codex_home / "auth.json").stat().st_size == 0, (
                "credential placeholder was written"
            )
            assert _stat(login) == login_before, "Codex rewrote the owner's auth.json"
    finally:
        try:
            _kill_server(socket)
            if connection is not None:
                connection.close()
        finally:
            # Only once nothing runs from them. A refusal keeps them all and says so, though `root`
            # is in the owner's own home: a live Codex may still be writing there.
            retire_codex_home(codex_home)
            for made in (root, repo_parent, tmux_directory):
                shutil.rmtree(made, ignore_errors=True)


async def _launched(service: _CodexService, preset: PermissionPreset) -> SessionId:
    """One fresh session under `preset`, through the service, at its composer."""
    harness = service.harness
    project_id = next(pid for pid, path in harness.projects.paths.items() if path == service.repo)
    launched = await harness.backend.sessions.launch(
        LaunchCommand(project_id, ProfileId("codex"), _key("bind"), "bind", permissions=preset)
    )
    session_id = launched.record.session_id
    if launched.record.state is SessionState.UNTRUSTED:
        await _answer_trust(harness, session_id)
    await _until_running(harness, session_id)
    return session_id


@pytest.mark.live_acceptance
@pytest.mark.parametrize("preset", list(PermissionPreset), ids=lambda preset: preset.value)
async def test_the_service_line_binds_a_real_codex_under_each_preset(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, preset: PermissionPreset
) -> None:
    """The pass pastes its real `!/path` line, Enter runs it, and the pane's own shell is named."""
    async with _codex_service(request.config, monkeypatch) as service:
        harness = service.harness
        activity = service.paths.activity_directory
        assert not str(activity).startswith("/tmp/"), activity
        session_id = await _launched(service, preset)
        assert await harness.binder.wait_bound(session_id, ProfileId("codex")), await _diagnosis(
            harness, service.repo, session_id, f"{preset} never bound its thread"
        )
        thread = thread_of(activity, str(session_id))

        # What the handoff writer will do: ask from the pane's own shell, by the installed verb.
        scratch = service.repo.parent / "tmp"
        answer = scratch / "answer.txt"
        script = scratch / "ask.sh"
        verb = Path(sys.executable).parent / "remote-agents"
        script.write_text(
            'printf \'thread=%s\\n\' "${CODEX_THREAD_ID-}" > "$1"\n'
            f"name=$({shlex.quote(str(verb))} session-id "
            f"--activity-dir {shlex.quote(str(activity))} 2>/dev/null)\n"
            'code=$?\nprintf \'name=%s\\ncode=%s\\ndone=1\\n\' "$name" "$code" >> "$1"\n',
            encoding="utf-8",
        )
        pane = ("tmux", "-S", str(service.socket), "send-keys", "-t", f"=ra-{session_id}:")
        for keys in (("-l", f"!sh {script} {answer}"), ("Enter",)):
            subprocess.run([*pane, *keys], capture_output=True, timeout=_GIT_SECONDS, check=True)
            await asyncio.sleep(1.0)
        seen = await asyncio.to_thread(_read_seen, answer, 30.0)
        screen = await harness.terminal.capture(session_id)
        assert seen == {
            "thread": thread,
            "name": str(session_id),
            "code": "0",
            "done": "1",
        }, f"{preset}: the pane's shell said {seen}, and the pane shows:\n{screen}"
        assert screen.count("bind-thread") <= 1, f"{preset}: the line ran twice:\n{screen}"
        if preset in (PermissionPreset.FULL_ACCESS, PermissionPreset.PROVIDER_DEFAULT):
            daemons = managed_daemons(service.codex_home)
            assert len(daemons) == 1, f"{preset}: {daemons}"


async def _sent_once_not_busy(
    terminal: TmuxTerminal, session_id: SessionId, line: str
) -> PromptDelivery:
    """The line, waiting out a pane that reads busy, as the binder's own pass does.

    A fresh Codex can read busy just after its composer appears (owner run of 2026-11-01). That
    refusal pastes nothing, so asking again is not a second send.
    """
    started = time.monotonic()
    while True:
        delivery = await terminal.send_binding_line(session_id, line)
        if delivery.reason not in (PromptReason.BUSY, PromptReason.BUSY_ON_SCREEN):
            return delivery
        assert time.monotonic() - started < COMPOSER_PATIENCE_SECONDS, (
            f"busy past the binder's patience:\n{await terminal.capture(session_id)}"
        )
        await asyncio.sleep(1.0)


@pytest.mark.live_acceptance
async def test_a_mangled_binding_line_is_cleared_by_c_u(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A line that lost its start is never submitted, and `C-u` leaves a composer that still works.

    The start is cut where it was really lost (a dialog ate the first 32 characters, drill of
    2026-10-31), so everything after the paste is the real check on the real screen.
    """
    async with _codex_service(request.config, monkeypatch) as service:
        harness = service.harness
        terminal = harness.terminal
        activity = service.paths.activity_directory
        session_id = await _launched(service, PermissionPreset.PROVIDER_DEFAULT)
        key = str(session_id)
        bindings = FileThreadBindings(activity)
        gateway = terminal._gateway
        deliver = gateway.deliver_prompt

        drafts = []

        async def losing_its_start(session, text, **arguments):
            steps = await deliver(session, text[32:], **arguments)
            drafts.append(composer_draft(steps.after_paste or "", codex_descriptor()))
            return steps

        monkeypatch.setattr(gateway, "deliver_prompt", losing_its_start)
        delivery = await _sent_once_not_busy(
            terminal, session_id, bind_thread_line(activity, key, bindings.mint(key))
        )
        monkeypatch.setattr(gateway, "deliver_prompt", deliver)
        assert delivery.outcome is PromptOutcome.UNCONFIRMED, delivery
        assert delivery.reason is PromptReason.DRAFT_NOT_SEEN, delivery

        descriptor = codex_descriptor()
        started = time.monotonic()
        screen = await terminal.capture(session_id)
        while composer_draft(screen, descriptor) != "" and time.monotonic() - started < 10.0:
            await asyncio.sleep(0.5)
            screen = await terminal.capture(session_id)
        assert drafts and drafts[-1], f"the cut line never reached the composer: {drafts}"
        assert composer_draft(screen, descriptor) == "", f"the draft stayed:\n{screen}"
        # Long enough for a submitted line to show its turn.
        await asyncio.sleep(3.0)
        screen = await terminal.capture(session_id)
        assert "esc to interrupt" not in screen, f"it reached the agent as a prompt:\n{screen}"
        assert thread_of(activity, key) is None, "a line that lost its start bound the thread"

        # The composer still takes the real line, with a fresh nonce.
        again = await _sent_once_not_busy(
            terminal, session_id, bind_thread_line(activity, key, bindings.mint(key, retry=True))
        )
        assert again.outcome is PromptOutcome.SENT, f"{again}\n{await terminal.capture(session_id)}"
        started = time.monotonic()
        while thread_of(activity, key) is None and time.monotonic() - started < 30.0:
            await asyncio.sleep(0.5)
        assert thread_of(activity, key) is not None, await terminal.capture(session_id)


async def _serve_native_restart(composition, restart, poll):
    """Production startup with its real boundary object and a non-network poll runner."""
    channels = channels_over(
        build_private_bot(7, 11), poll, secrets=TelegramSecrets("unused", 7, 11)
    )
    await _serve_with_reconciliation(
        replace(composition, channels=channels, restart_resume=restart), 3600
    )


_FOLDER_NATIVE_NAME = "ra-bl141-native"
_FOLDER_NATIVE_SEED = "Reply exactly RA_FOLDER_NATIVE_OK. Do not use tools or change files."
_FOLDER_NATIVE_TURN_AUTH = "owner-approved-one-turn"


def _folder_native_prompt_guard(attempts, *, allowed_session=None, deliver=None):
    """Deny all input by default; an explicit grant permits one exact owned-session send."""

    async def guarded(session_id, text):
        attempts.append((session_id, text))
        assert (
            deliver is not None
            and allowed_session is not None
            and session_id == allowed_session
            and text == _FOLDER_NATIVE_SEED
            and len(attempts) == 1
        ), "this qualification forbids every model prompt/nudge outside its explicit one-turn grant"
        # Consume the grant before awaiting delivery. Failure, cancellation and WAIT never retry.
        return await deliver(session_id, text)

    return guarded


async def _name_folder_native_thread(paths, thread):
    """Name the actual private thread through Codex's metadata API, with no model turn."""
    protocol = JsonRpcProcess((str(paths.home / ".local/bin/codex"), "app-server"))
    try:
        await protocol.request("thread/name/set", {"threadId": thread, "name": _FOLDER_NATIVE_NAME})
    finally:
        await protocol.close()


def _folder_native_history_eligible(metadata, *, pane_idle):
    """The installed paginated store lists a nonempty preview; legacy event flags may stay zero."""
    return metadata.get("preview_nonempty") == 1 and pane_idle is True


def _folder_native_metadata(home, thread):
    """Read only the fixture thread's persistence metadata, never its transcript or auth."""
    for path in sorted(home.glob("state_*.sqlite")):
        try:
            connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)
            try:
                connection.row_factory = sqlite3.Row
                row = connection.execute(
                    "SELECT id, cwd, name, has_user_event, archived, history_mode, "
                    "source, model_provider, "
                    "preview <> '' AS preview_nonempty "
                    "FROM threads WHERE id = ?",
                    (thread,),
                ).fetchone()
                if row is not None:
                    return {"database": path.name, **dict(row)}
            finally:
                connection.close()
        except sqlite3.Error as error:
            return {"database": path.name, "error": type(error).__name__}
    return {"found": False}


# BL-141: model-free qualification beyond the regular-root native bundle.
_FOLDER_NATIVE_WAIT = 15
_FOLDER_NATIVE_TURN_WAIT = 120
_FOLDER_SESSION_FIELDS = ("project", "thread", "folder", "preset", "intent", "cwd", "argv")
_FOLDER_NATIVE_CHECKS = (
    "fixture",
    "execution",
    "workflow",
    "native.version",
    "folder.prepare",
    "settings.write",
    "settings.read",
    "fresh.launch",
    "fresh.target",
    "fresh.flags",
    "fresh.ready",
    "native.binding",
    "native.identity",
    "native.name_api",
    "native.saved_name",
    "native.cwd",
    "source.end",
    "catalogue.service",
    "catalogue.resolve",
    "catalogue.folder",
    "catalogue.project_root",
    "manual.selection",
    "manual.launch",
    "manual.target",
    "manual.created",
    "manual.flags",
    "manual.ready",
    *(f"manual.{field}" for field in _FOLDER_SESSION_FIELDS),
    "restart.stop_server",
    "restart.server_absent",
    "restart.compose",
    "restart.build",
    "restart.startup",
    "restart.unchecked",
    "restart.report",
    "restart.outcome",
    "restart.new_id",
    "restart.target",
    "restart.ready",
    *(f"restart.{field}" for field in _FOLDER_SESSION_FIELDS),
    "restart.single_running",
    "qualified.manual",
    "qualified.restart",
    "diagnostics.sessions",
    "diagnostics.native",
    "diagnostics.panes",
    "prompt_budget",
    "cleanup",
)


async def _folder_ready(harness, record):
    if record.state is SessionState.UNTRUSTED:
        await _answer_trust(harness, record.session_id)
    return await _until_running(harness, record.session_id)


def _folder_record(record, project, agent):
    """Only follow a typed session in this fixture's expected project and profile."""
    assert isinstance(record, SessionRecord), "expected an actual SessionRecord"
    assert isinstance(record.session_id, SessionId), "invalid managed session id"
    assert record.project_id == project, "session belongs to an unexpected project"
    assert record.profile_id == agent, "session belongs to an unexpected profile"
    return record


async def _folder_session_checks(prefix, harness, record, native, outside, thread, project, checks):
    dependency = (f"{prefix}.ready",)
    sid = None if record is None else record.session_id
    await checks.run(
        f"{prefix}.project",
        lambda: record.project_id,
        requires=dependency,
        expect=lambda value: value == project,
    )
    await checks.run(
        f"{prefix}.thread",
        lambda: record.resume_source_id,
        requires=dependency,
        expect=lambda value: value == thread,
    )
    await checks.run(
        f"{prefix}.folder",
        lambda: SQLiteFolderBindings(
            harness.backend.sessions._store._connection, accept=acceptable_root
        ).folder_for(sid),
        requires=dependency,
        expect=lambda value: value == outside,
    )
    await checks.run(
        f"{prefix}.preset",
        lambda: harness.backend.sessions.permission_preset(sid),
        requires=dependency,
        expect=lambda value: value is PermissionPreset.FULL_ACCESS,
    )
    intent = await checks.run(
        f"{prefix}.intent",
        lambda: json.loads((native.paths.intent_directory / f"{sid}.json").read_text()),
        requires=dependency,
    )
    await checks.run(
        f"{prefix}.cwd",
        lambda: intent["cwd"],
        requires=(f"{prefix}.intent",),
        expect=lambda value: value == str(outside),
    )
    await checks.run(
        f"{prefix}.argv",
        lambda: intent["argv"],
        requires=(f"{prefix}.intent",),
        expect=lambda value: thread in value,
    )


async def _collect_folder_native(native, checks, prompt_attempts, record, *, allow_turn=False):
    harness = native.harness
    original_send = harness.terminal.send_prompt
    harness.terminal.send_prompt = _folder_native_prompt_guard(prompt_attempts)
    sessions = harness.backend.sessions
    agent = ProfileId("codex")
    project = next(key for key, path in harness.projects.paths.items() if path == native.repo)
    outside = native.repo.parent / "outside-folder"
    query = ConversationCatalogueQuery(1, 50, agent, project)
    version = await checks.run(
        "native.version",
        lambda: asyncio.to_thread(
            subprocess.run,
            [str(native.paths.home / ".local/bin/codex"), "--version"],
            capture_output=True,
            text=True,
            check=True,
            timeout=20,
        ),
        seconds=22,
    )
    if version is not None:
        record("native_version", version=version.stdout.strip())

    def prepare():
        assert outside != native.repo and outside not in harness.projects.paths.values()
        outside.mkdir()
        _git(outside, "init", "-q", "--template=")

    await checks.run("folder.prepare", prepare)
    # These are independent of catalogue discovery and native startup.
    await checks.run(
        "settings.write",
        lambda: harness.backend.permission_presets.set(ProfileId("codex"), PermissionPreset.ASK),
    )
    await checks.run(
        "settings.read",
        lambda: harness.backend.permission_presets.read(ProfileId("codex")),
        expect=lambda value: value is PermissionPreset.ASK,
    )
    launched = await checks.run(
        "fresh.launch",
        lambda: sessions.launch(
            LaunchCommand(
                project,
                agent,
                _key("outside-fresh"),
                permissions=PermissionPreset.FULL_ACCESS,
                folder=outside,
            )
        ),
        requires=("folder.prepare",),
    )
    source_record = await checks.run(
        "fresh.target",
        lambda: _folder_record(launched.record, project, agent),
        requires=("fresh.launch",),
    )
    await checks.run(
        "fresh.flags",
        lambda: (launched.folder_unavailable, launched.worktree_removed, launched.worktree_failed),
        requires=("fresh.launch",),
        expect=lambda value: value == (False, False, None),
    )
    first = None if source_record is None else source_record.session_id
    await checks.run(
        "fresh.ready", lambda: _folder_ready(harness, source_record), requires=("fresh.target",)
    )
    await checks.run(
        "native.binding",
        lambda: harness.binder.wait_bound(first, agent),
        requires=("fresh.ready",),
        expect=bool,
    )
    thread = await checks.run(
        "native.identity",
        lambda: thread_of(native.paths.activity_directory, str(first)),
        requires=("native.binding",),
        expect=bool,
    )
    await checks.run(
        "native.name_api",
        lambda: _name_folder_native_thread(native.paths, thread),
        requires=("native.identity",),
        seconds=12,
    )

    async def saved_name():
        deadline = time.monotonic() + _FOLDER_NATIVE_WAIT
        while True:
            metadata = _folder_native_metadata(native.codex_home, thread)
            if metadata.get("name") == _FOLDER_NATIVE_NAME or time.monotonic() >= deadline:
                record("native_persistence", metadata=metadata)
                return metadata.get("name")
            await asyncio.sleep(0.25)

    # A naming failure does not prevent ending/listing the real bound thread.
    await checks.run(
        "native.saved_name",
        saved_name,
        requires=("native.identity",),
        expect=lambda value: value == _FOLDER_NATIVE_NAME,
        seconds=18,
    )
    await checks.run(
        "native.cwd",
        lambda: _folder_native_metadata(native.codex_home, thread).get("cwd"),
        requires=("native.identity",),
        expect=lambda value: value == str(outside),
    )

    if allow_turn:

        async def seed_turn():
            harness.terminal.send_prompt = _folder_native_prompt_guard(
                prompt_attempts, allowed_session=first, deliver=original_send
            )
            try:
                outcome = await harness.terminal.send_prompt(first, _FOLDER_NATIVE_SEED)
                assert delivery_verdict(outcome) is DeliveryVerdict.SENT, outcome
                record("native_user_turn_sent", session=str(first), prompt=_FOLDER_NATIVE_SEED)
            finally:
                harness.terminal.send_prompt = _folder_native_prompt_guard(prompt_attempts)

        await checks.run(
            "native.user_turn",
            seed_turn,
            requires=("fresh.ready", "native.identity"),
            seconds=15,
        )

        async def history_ready():
            deadline = time.monotonic() + _FOLDER_NATIVE_TURN_WAIT
            while True:
                metadata = _folder_native_metadata(native.codex_home, thread)
                if _folder_native_history_eligible(
                    metadata, pane_idle=await harness.terminal.pane_idle(first)
                ):
                    record("native_history_eligible", metadata=metadata)
                    return
                assert time.monotonic() < deadline, metadata
                await asyncio.sleep(0.5)

        await checks.run(
            "native.history_ready",
            history_ready,
            requires=("native.user_turn",),
            seconds=125,
        )

    async def end_source():
        await sessions.force_stop(ForceStopCommand(first))
        if (await sessions._store.get(first)).state is SessionState.PRESERVED:
            await sessions.cleanup(CleanupCommand(first))
        return (await sessions._store.get(first)).state

    await checks.run(
        "source.end",
        end_source,
        requires=("fresh.target",),
        expect=lambda value: value is SessionState.ENDED,
    )
    await checks.run(
        "catalogue.service",
        lambda: harness.backend.conversations.catalogue(query),
        expect=lambda value: value.unavailable_reason is None,
    )

    async def discover():
        deadline = time.monotonic() + _FOLDER_NATIVE_WAIT
        while True:
            page = await harness.backend.conversations.catalogue(query)
            assert page.unavailable_reason is None, page.unavailable_reason
            for summary in page.conversations:
                candidate = await harness.backend.conversations.resolve_for_resume(
                    summary.reference
                )
                # ProviderConversationId is a dataclass wrapper, not a str subclass.
                if candidate is not None and candidate.provider_conversation_id.value == thread:
                    return candidate
            if time.monotonic() >= deadline:
                record("native_catalogue_missing", listed_count=len(page.conversations))
                return None
            await asyncio.sleep(0.5)

    selected = await checks.run(
        "catalogue.resolve",
        discover,
        requires=("catalogue.service", "native.identity", "source.end"),
        expect=lambda value: value is not None,
        seconds=22,
    )
    await checks.run(
        "catalogue.folder",
        lambda: selected.folder,
        requires=("catalogue.resolve",),
        expect=lambda value: value == outside,
    )
    await checks.run(
        "catalogue.project_root",
        lambda: selected.project_root,
        requires=("catalogue.resolve",),
        expect=lambda value: value == native.repo,
    )

    def selection():
        if checks.ok("catalogue.folder", "catalogue.project_root"):
            record("manual_selection_provenance", mode="real_catalogue")
            return selected
        # Diagnostic continuation only: use the independently bound actual native id.
        # This can expose resume/restart errors, but cannot qualify catalogue acceptance.
        record("manual_selection_provenance", mode="observed_thread_diagnostic_only")
        reference = ConversationReference("c-" + hashlib.sha256(thread.encode()).hexdigest())
        summary = ConversationSummary(
            reference, agent, project, ConversationState.RESUMABLE, datetime.now(UTC)
        )
        return ResolvedConversation(summary, ProviderConversationId(thread), outside, native.repo)

    choice = await checks.run(
        "manual.selection", selection, requires=("native.identity", "source.end")
    )
    manual = await checks.run(
        "manual.launch",
        lambda: sessions.resume(
            ResumeCommand(
                project,
                agent,
                choice,
                _key("outside-manual"),
                permissions=PermissionPreset.FULL_ACCESS,
            )
        ),
        requires=("manual.selection",),
    )
    manual_target = await checks.run(
        "manual.target",
        lambda: _folder_record(manual.record, project, agent),
        requires=("manual.launch",),
    )
    await checks.run(
        "manual.created",
        lambda: manual.created,
        requires=("manual.launch",),
        expect=lambda value: value is True,
    )
    await checks.run(
        "manual.flags",
        lambda: (manual.folder_unavailable, manual.worktree_removed, manual.pane_unavailable),
        requires=("manual.launch",),
        expect=lambda value: value == (False, False, False),
    )
    mid = None if manual_target is None else manual_target.session_id
    manual_record = await checks.run(
        "manual.ready", lambda: _folder_ready(harness, manual_target), requires=("manual.target",)
    )
    await _folder_session_checks(
        "manual", harness, manual_record, native, outside, thread, project, checks
    )

    await checks.run(
        "restart.stop_server", lambda: _kill_server(native.socket), requires=("manual.ready",)
    )
    await checks.run(
        "restart.server_absent",
        harness.terminal.server_started_at,
        requires=("restart.stop_server",),
        expect=lambda value: value is None,
    )
    # Composition/build checks remain reachable even if native resume failed.
    fresh = await checks.run(
        "restart.compose",
        lambda: _compose(
            load_config(native.paths.config_path), sessions._store._connection, native.paths
        ),
    )
    notices = []

    async def enabled():
        return True

    async def notify(reports, unchecked):
        notices.append((reports, unchecked))

    def build():
        fresh.terminal.send_prompt = _folder_native_prompt_guard(prompt_attempts)
        connection = sessions._store._connection
        return build_restart_resume(
            store=fresh.backend.sessions._store,
            terminal=fresh.terminal,
            turn_markers=FileTurnMarkers(native.paths.activity_directory),
            conversation_marks=FileConversationMarks(native.paths.activity_directory),
            started_marks=FileStartedMarks(native.paths.activity_directory),
            rollovers=SQLiteRolloverStore(connection),
            capabilities=fresh.backend.conversations.capabilities,
            outcomes=SQLiteInterruptedResumes(connection),
            resume=fresh.backend.sessions.resume,
            folder_of=SQLiteWorktreeStore(connection).folder_for,
            bound_folder_of=SQLiteFolderBindings(connection, accept=acceptable_root).folder_for,
            enabled=enabled,
            notify=notify,
            stopping=lambda: False,
            lock_path=native.paths.database_path.with_name("restart-resume.lock"),
        )

    restart = await checks.run("restart.build", build, requires=("restart.compose",))

    async def poll(_secrets, _boundary):
        async with asyncio.timeout(150):
            while not notices:
                await asyncio.sleep(0.5)

    await checks.run(
        "restart.startup",
        lambda: _serve_native_restart(fresh.composition, restart, poll),
        requires=("manual.ready", "restart.server_absent", "restart.build"),
        seconds=160,
    )
    await checks.run(
        "restart.unchecked",
        lambda: notices[0][1],
        requires=("restart.startup",),
        expect=lambda value: value == 0,
    )

    def matching_report():
        matching = [item for item in notices[0][0] if item.record.session_id == mid]
        assert len(matching) == 1, f"expected one matching report, got {len(matching)}"
        return matching[0]

    report = await checks.run("restart.report", matching_report, requires=("restart.startup",))
    await checks.run(
        "restart.outcome",
        lambda: report.outcome,
        requires=("restart.report",),
        expect=lambda value: value.startswith("resumed:"),
    )
    rid = await checks.run(
        "restart.new_id",
        lambda: report.new_session_id,
        requires=("restart.report",),
        expect=lambda value: value is not None,
    )

    async def resumed_target():
        row = await fresh.backend.sessions._store.get(rid)
        return _folder_record(row, project, agent)

    target = await checks.run("restart.target", resumed_target, requires=("restart.new_id",))
    restored = await checks.run(
        "restart.ready", lambda: _folder_ready(fresh, target), requires=("restart.target",)
    )
    await _folder_session_checks(
        "restart", fresh, restored, native, outside, thread, project, checks
    )
    await checks.run(
        "restart.single_running",
        lambda: fresh.backend.sessions.list_sessions(),
        requires=("restart.ready",),
        expect=lambda rows: (
            [item.session_id for item in rows if item.state is SessionState.RUNNING] == [rid]
        ),
    )
    await checks.run(
        "qualified.manual",
        lambda: True,
        requires=(
            *(("native.history_ready",) if allow_turn else ()),
            "catalogue.folder",
            "catalogue.project_root",
            "settings.read",
            "manual.created",
            "manual.flags",
            *(f"manual.{field}" for field in _FOLDER_SESSION_FIELDS),
        ),
    )
    await checks.run(
        "qualified.restart",
        lambda: True,
        requires=(
            "qualified.manual",
            "restart.unchecked",
            "restart.outcome",
            "restart.single_running",
            *(f"restart.{field}" for field in _FOLDER_SESSION_FIELDS),
        ),
    )


async def _folder_native_diagnostics(native, checks, record):
    async def sessions():
        rows = await native.harness.backend.sessions.list_sessions()
        record(
            "session_snapshot",
            sessions=[
                {
                    "session": str(row.session_id),
                    "project": str(row.project_id),
                    "state": row.state.value,
                    "resume_source_id": row.resume_source_id,
                }
                for row in rows
            ],
        )

    async def metadata():
        rows = []
        for row in await native.harness.backend.sessions.list_sessions():
            thread = (
                thread_of(native.paths.activity_directory, str(row.session_id))
                or row.resume_source_id
            )
            if thread:
                rows.append(_folder_native_metadata(native.codex_home, thread))
        record("native_metadata_snapshot", threads=rows)

    async def panes():
        terminal = native.harness.terminal
        observations = await terminal.managed_observations()
        for observation in observations:
            record(
                "private_pane_snapshot",
                session=str(observation.session_id),
                screen=(await terminal.capture(observation.session_id))[-12000:],
            )

    for name, operation in (("sessions", sessions), ("native", metadata), ("panes", panes)):
        await checks.run(f"diagnostics.{name}", operation, seconds=10, finalizer=True)


# One bounded run collects reachable failures; dependent checks remain explicitly blocked.
@pytest.mark.live_acceptance
async def test_native_nondefault_folder_catalogue_manual_and_restart_resume(request, monkeypatch):
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("opt in to the isolated model-free native qualification")
    authorization = os.environ.get("RA_FOLDER_NATIVE_TURN_AUTHORIZATION", "")
    if authorization not in ("", _FOLDER_NATIVE_TURN_AUTH):
        pytest.fail("unrecognized native model-turn authorization")
    allow_turn = authorization == _FOLDER_NATIVE_TURN_AUTH
    output = os.environ.get("RA_FOLDER_BOUND_NATIVE_OUT")
    if not output or not Path(output).is_absolute():
        pytest.fail("RA_FOLDER_BOUND_NATIVE_OUT must name a fresh absolute private receipt")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(output, flags, 0o600), "w", encoding="utf-8") as receipt:
        with os.fdopen(
            os.open(output + ".summary.json", flags, 0o600), "w", encoding="utf-8"
        ) as summary_file:

            def record(step, **details):
                receipt.write(
                    json.dumps({"at": datetime.now(UTC).isoformat(), "step": step, **details})
                    + "\n"
                )
                receipt.flush()
                os.fsync(receipt.fileno())

            record(
                "started",
                model_prompts_allowed=allow_turn,
                model_prompt_budget=int(allow_turn),
                collection="all_reachable_checks",
            )
            names = _FOLDER_NATIVE_CHECKS + (
                ("native.user_turn", "native.history_ready") if allow_turn else ()
            )
            checks = NativeChecks(names, record)
            prompt_attempts = []
            context = _codex_service(request.config, monkeypatch, catalogue_observer=record)
            try:
                try:
                    native = await context.__aenter__()
                except BaseException as error:
                    checks.failure("fixture", error)
                    raise
                checks.put("fixture", "passed")
                try:
                    await checks.run(
                        "workflow",
                        lambda: _collect_folder_native(
                            native, checks, prompt_attempts, record, allow_turn=allow_turn
                        ),
                        seconds=420,
                    )
                    await _folder_native_diagnostics(native, checks, record)
                except BaseException as error:
                    checks.failure("execution", error)
                    raise
                else:
                    checks.put("execution", "passed")
                finally:
                    # Run credential invariants and teardown even when collection failed.
                    await checks.run(
                        "cleanup",
                        lambda: context.__aexit__(None, None, None),
                        seconds=60,
                        finalizer=True,
                    )
            finally:
                await checks.run(
                    "prompt_budget",
                    lambda: prompt_attempts,
                    expect=lambda value: (
                        len(value) == int(allow_turn)
                        and all(text == _FOLDER_NATIVE_SEED for _, text in value)
                    ),
                    finalizer=True,
                )
                summary = checks.finish()
                summary_file.write(json.dumps(summary, indent=2) + "\n")
                summary_file.flush()
                os.fsync(summary_file.fileno())
                if summary["qualification"] == "passed":
                    record("passed_and_cleanup_complete", model_prompts_sent=int(allow_turn))
            assert summary["qualification"] == "passed", (
                f"Native check report: {len(summary['failed'])} failed, "
                f"{len(summary['blocked'])} blocked. "
                f"Failures: {', '.join(summary['failed'])}. Full report: {output}.summary.json"
            )
