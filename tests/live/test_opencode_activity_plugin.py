"""Opt-in proof that a real OpenCode turn loads this project's own generated plugin.

Everything the drill writes is disposable. The plugin, the `opencode.json` naming it and every
byte of OpenCode's writable state live under this test's temporary directory, reached through a
throwaway ``XDG_CONFIG_HOME`` and ``XDG_DATA_HOME``; the owner's real configuration, their real
``opencode.db`` and the service's production spool are neither read nor written.

**That last part is a correction of the measurement drill this vertical was built on.** Stage 4
(`docs/acceptance-2026-09-06-opencode-activity.md`) relocated only ``XDG_CONFIG_HOME``,
deliberately, so the owner's credentials would work — and the consequence, which the document
records rather than hides, is that both completing runs persisted as live session rows in the
owner's real OpenCode database. A disposable data home that holds the owner's `auth.json` keeps
the entitlement and drops the pollution. OpenCode runs inside `native_isolation.opencode_command`'s
confinement, where that login is bound read-only over an empty placeholder, so a token refresh
cannot replace the owner's file (BL-135; it was a symlink until 2026-11-20). The credential is
never opened, copied, logged or modified here; only OpenCode reads it, and every run asserts the
owner's file kept its inode, size and time.

What this drill proves that no other test can: `tests/provider_contract` drives the generated
file under a bare `node` harness this project wrote, so it proves the *plugin* behaves. Only a
real `opencode` proves the thing nobody can assert from the outside — that OpenCode loads a
`plugin` entry this installer wrote and delivers `session.idle` to it.

**It proved it on 2026-09-07**, against a real `opencode 1.18.16` turn: a `completed` from
`session.idle`, a `needs_answer` from `permission.asked` carrying `ask: "bash"` and no command,
nothing at all from an unmanaged turn, and a config restored byte-for-byte afterwards.

The first attempt, a day earlier, proved nothing — every run was blocked upstream of the plugin
by a provider at its usage limit. That is kept here rather than deleted because of what finding
it out was worth: it explained Stage 4's three unexplained hangs, and it is why this file
classifies a silent `opencode run` from the log instead of waiting out a timeout. The docstring
claiming the drill was still unproven survived a commit that made it green, and a close-out
evaluator found it — in the one artifact that commit had nominated as the durable record
precisely so a stale claim could not hide in the commit log.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from native_isolation import opencode_command, owner_opencode_login
from opencode_roster import put_on_roster

from remote_agents.adapters.agents.registry import install_agent_hooks, remove_agent_hooks
from remote_agents.adapters.agents.turn_markers import FileConversationMarks
from remote_agents.application.activity import drain_activity
from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import opencode_session_id
from remote_agents.ports.agent_activity import ActivityKind, AskClass, ask_class
from remote_agents.ports.session_identity import SESSION_ID_VARIABLE

_TURN = "Reply with exactly the word: spooled"

#: A turn that needs an approval. `opencode run` is non-interactive and auto-rejects, but the
#: `event` stream carries `permission.asked` either way -- which is the route this project relies
#: on, and the reason it never had to settle whether the typed `permission.ask` hook is usable.
_APPROVAL_TURN = (
    "Use your bash tool to run exactly this command: echo measured. "
    "Do not answer from memory and do not simulate it — actually run the tool, "
    "then report the output."
)

#: Markers of an unavailable model, matched against OpenCode's **log file** and not its output.
#:
#: The log is where they appear, and that is the whole point of this table. `opencode run` prints
#: nothing at all when a provider refuses: it retries the stream with backoff and never exits, so
#: a drill watching stdout sees a silent process and calls it a hang. That is exactly what Stage 4
#: recorded -- "three runs hung ... Recorded because it bears on how a live drill should be
#: driven; not understood, and not claimed to be" -- and it is understood now. The first attempt
#: at this drill reproduced it: 300 seconds of silence, and one line in
#: `$XDG_DATA_HOME/opencode/log/opencode.log` reading
#: `AI_APICallError: The usage limit has been reached`.
_BLOCKED_LOG = {
    "quota or billing": ("usage limit", "rate limit", "billing", "credits", "quota exceeded"),
    # `token refresh failed`: an expired OAuth login whose refresh is refused, which OpenCode
    # 1.19.3 prints on stderr only (`Error: Token refresh failed: 401`, 2026-11-19).
    "authentication": (
        "unauthorized",
        "invalid api key",
        "not authenticated",
        "token refresh failed",
    ),
    "network": ("econnrefused", "connection refused", "enotfound"),
}

#: Long enough for a real turn, short enough that an unavailable model is reported rather than
#: waited out. A provider that is going to answer answers in seconds; one that is not never will.
_TURN_TIMEOUT_SECONDS = 120


def _requirements(tmp_path: Path) -> tuple[Path, Path, dict[str, str], tuple[str, ...]]:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    if shutil.which("opencode") is None:
        pytest.skip("BLOCKED: executable_missing")
    if shutil.which("bwrap") is None:
        pytest.skip("BLOCKED: read-only credential isolation requires Linux bwrap")

    config_home = tmp_path / "config"
    data_home = tmp_path / "data"
    (config_home / "opencode").mkdir(parents=True)
    (data_home / "opencode").mkdir(parents=True)

    if not owner_opencode_login().is_file():
        pytest.skip("BLOCKED: OpenCode is not logged in")
    # `tmp_path` is the one writable root: both XDG homes, the workspace and the spool.
    command = opencode_command(Path(shutil.which("opencode")), tmp_path, data_home)

    settings = config_home / "opencode" / "opencode.json"
    # `bash: ask` makes the approval half deterministic. Without it whether `permission.asked`
    # fires depends on the model choosing to call the tool and on the default policy, and a drill
    # whose assertion is skipped on the model's whim proves nothing on the runs it does not skip.
    settings.write_text(
        json.dumps(
            {"$schema": "https://opencode.ai/config.json", "permission": {"bash": "ask"}},
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    spool = tmp_path / "activity"

    install_agent_hooks(
        settings,
        executable=Path(sys.executable),
        activity_directory=spool,
        provider="opencode",
    )
    plugin = settings.parent / "remote-agents-activity" / "index.mjs"
    assert plugin.is_file(), "the drill must exercise a plugin the real installer wrote"
    assert json.loads(settings.read_text(encoding="utf-8"))["plugin"] == [plugin.parent.as_uri()]

    environment = {
        **os.environ,
        "XDG_CONFIG_HOME": str(config_home),
        "XDG_DATA_HOME": str(data_home),
    }
    # This pytest process can itself be a managed agent turn. Its identity belongs to the parent,
    # not to the disposable child, so inheritance is an explicit opt-in rather than an accidental
    # second managed session -- the same reasoning `test_codex_activity_hooks.py` records.
    environment.pop(SESSION_ID_VARIABLE, None)
    environment.pop("REMOTE_AGENTS_OPENCODE_SESSION", None)
    return workspace, spool, environment, command


def _stat(path: Path) -> tuple[int, int, int]:
    """Inode, size and mtime: enough to see a file rewritten in place or replaced."""
    found = path.stat()
    return found.st_ino, found.st_size, found.st_mtime_ns


def _login_untouched(environment: dict[str, str], before: tuple[int, int, int]) -> None:
    placeholder = Path(environment["XDG_DATA_HOME"]) / "opencode" / "auth.json"
    assert not placeholder.is_symlink() and placeholder.stat().st_size == 0, (
        "credential placeholder was written"
    )
    assert _stat(owner_opencode_login()) == before, (
        "OpenCode rewrote the owner's auth.json, or the owner's own OpenCode refreshed it meanwhile"
    )


def _blocked_reason(environment: dict[str, str], stderr: str = "") -> str | None:
    """Classify an unavailable model from OpenCode's own log and its stderr, or `None`.

    Both: a refused login is printed on stderr and never logged (opencode 1.19.3).
    """
    log = Path(environment["XDG_DATA_HOME"]) / "opencode" / "log" / "opencode.log"
    try:
        text = log.read_text(encoding="utf-8", errors="replace").lower()
    except OSError:
        text = ""
    text += "\n" + stderr.lower()
    return next(
        (name for name, markers in _BLOCKED_LOG.items() if any(m in text for m in markers)),
        None,
    )


def _refuse_to_blame_the_environment_for_our_own_file(environment: dict[str, str]) -> None:
    """Fail, rather than skip, when the config this installer wrote is what went wrong."""
    settings = Path(environment["XDG_CONFIG_HOME"]) / "opencode" / "opencode.json"
    plugin = settings.parent / "remote-agents-activity" / "index.mjs"
    document = json.loads(settings.read_text(encoding="utf-8"))
    assert document.get("plugin") == [plugin.parent.as_uri()], (
        "`opencode` did not finish and the config this installer wrote is not the one it wrote; "
        "that is a defect here, not an unavailable model"
    )
    assert plugin.is_file(), (
        "`opencode` did not finish and the plugin file the config names is gone; that is a "
        "defect here, not an unavailable model"
    )


#: A model for the drill's turn, as `provider/model`, when the default one cannot answer: set
#: on 2026-11-19 to an ollama-cloud model because the OpenAI login had expired (owner, OD-5).
_MODEL_VARIABLE = "REMOTE_AGENTS_OPENCODE_DRILL_MODEL"


def _run_opencode(
    workspace: Path, command: tuple[str, ...], environment: dict[str, str], turn: str = _TURN
) -> None:
    model = environment.get(_MODEL_VARIABLE)
    login_before = _stat(owner_opencode_login())
    version = subprocess.check_output(
        [*command, "--version"], cwd=workspace, env=environment, text=True, timeout=15
    )
    options: list[str] = []
    if version.strip().startswith("opencode v2."):
        options.append("--standalone")
        if managed := environment.get(SESSION_ID_VARIABLE):
            root = opencode_session_id(managed)
            environment = environment | {"REMOTE_AGENTS_OPENCODE_SESSION": root}
            spool = workspace.parent / "activity"
            put_on_roster(spool, workspace, {SessionId.parse(managed): root})
            options.extend(("--session", root))
    try:
        completed = subprocess.run(
            [*command, "run", *options, *(("--model", model) if model else ()), turn],
            check=False,
            capture_output=True,
            text=True,
            timeout=_TURN_TIMEOUT_SECONDS,
            cwd=workspace,
            env=environment,
        )
    except subprocess.TimeoutExpired:
        # A silent process is the *symptom* of a refused provider, never the diagnosis. Ask the
        # log before calling it a hang -- and if the log is silent too, say that the drill could
        # not start rather than that the plugin failed, because nothing here has been tested yet.
        #
        # But first rule out the one cause that WOULD be ours. A second independent review named
        # the residual ambiguity: this branch reports every unexplained timeout as environmental,
        # so an `opencode.json` this installer had corrupted would skip with a message reading
        # "the model path is unavailable" and be indistinguishable from a spent quota. Checking
        # the artifact we wrote turns that one case back into a failure.
        _refuse_to_blame_the_environment_for_our_own_file(environment)
        reason = _blocked_reason(environment)
        pytest.skip(
            f"BLOCKED: OpenCode {reason} is unavailable for the live drill"
            if reason
            else "BLOCKED: `opencode run` did not finish and its log names no cause; the model "
            "path is unavailable, which is upstream of anything this drill tests"
        )
    finally:
        # However the run ended, before its skip or failure is reported (BL-135).
        _login_untouched(environment, login_before)
    if completed.returncode == 0:
        # A completed turn is a completed turn. The log is only consulted when something went
        # wrong, because it accumulates across runs and a *transient* refusal on a turn that
        # nonetheless succeeded would otherwise turn a real green into a silent named skip --
        # the failure mode this whole classifier exists to prevent, pointed the other way. A
        # close-out evaluator found it.
        return
    reason = _blocked_reason(environment, completed.stderr or "")
    if reason is not None:
        pytest.skip(f"BLOCKED: OpenCode {reason} is unavailable for the live drill")
    raise AssertionError(completed.stderr or f"`opencode run` exited {completed.returncode}")


@pytest.mark.live_profile
def test_a_managed_opencode_turn_spools_its_own_completion(tmp_path: Path) -> None:
    """The one link no harness of ours can prove: OpenCode loading the file we installed."""
    workspace, spool, environment, command = _requirements(tmp_path)
    session_id = SessionId.new()

    _run_opencode(workspace, command, {**environment, SESSION_ID_VARIABLE: str(session_id)})

    activities = drain_activity(spool)
    assert activities, "a managed OpenCode turn spooled nothing; the plugin did not run"
    completions = [one for one in activities if one.kind is ActivityKind.COMPLETED]
    assert completions, f"no completion among {[one.kind for one in activities]}"
    for activity in activities:
        assert activity.session_id == str(session_id)
    # v1 `session.idle` carries no words; v2 `session.execution.succeeded` carries the turn's
    # bounded final text (Task 3.1). No non-completion activity carries a detail in either.
    assert all(one.detail is None for one in activities if one.kind is not ActivityKind.COMPLETED)
    assert all(one.detail is None or one.detail == "spooled" for one in completions), completions


def _opencode_session_ids(data_home: Path) -> set[str]:
    """The session ids OpenCode itself recorded in the disposable data home, read-only.

    OpenCode 1.19.3 keeps sessions in `opencode.db`'s `session` table (measured 2026-11-19).
    """
    database = data_home / "opencode" / "opencode.db"
    connection = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
    try:
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_schema WHERE type='table'")
        }
        return {
            row[0]
            for table in ("session", "session_v2")
            if table in tables
            for row in connection.execute(f"SELECT id FROM {table}")
        }
    finally:
        connection.close()


@pytest.mark.live_profile
def test_a_managed_opencode_turn_marks_opencodes_own_conversation(tmp_path: Path) -> None:
    """`session.idle` names OpenCode's own session, the id `opencode --session` resumes (BL-134).

    One short turn (owner, 2026-11-18, OD-4). The mark must hold an id OpenCode itself wrote
    under the disposable data home, and no spooled record may carry it.
    """
    workspace, spool, environment, command = _requirements(tmp_path)
    session_id = SessionId.new()

    _run_opencode(workspace, command, {**environment, SESSION_ID_VARIABLE: str(session_id)})

    mark = FileConversationMarks(spool).latest(str(session_id))
    assert mark is not None and mark.startswith("ses_"), mark
    assert mark in _opencode_session_ids(Path(environment["XDG_DATA_HOME"])), (
        f"{mark} is not a session in the disposable OpenCode database"
    )
    records = [path.read_text(encoding="utf-8") for path in spool.glob("*.json")]
    assert records, "the turn spooled no record"
    assert not any(mark in text for text in records)


@pytest.mark.live_profile
def test_an_unmanaged_opencode_turn_spools_nothing(tmp_path: Path) -> None:
    """The plugin loads in every session on the host; only a managed one may write."""
    workspace, spool, environment, command = _requirements(tmp_path)

    _run_opencode(workspace, command, environment)

    assert drain_activity(spool) == ()
    assert not spool.exists() or list(spool.iterdir()) == []


@pytest.mark.live_profile
def test_the_drill_leaves_the_configuration_as_it_found_it(tmp_path: Path) -> None:
    """Reversibility asserted against a config a real OpenCode has since loaded and written."""
    workspace, _spool, environment, command = _requirements(tmp_path)
    settings = Path(environment["XDG_CONFIG_HOME"]) / "opencode" / "opencode.json"
    plugin = settings.parent / "remote-agents-activity" / "index.mjs"

    _run_opencode(workspace, command, environment)
    remove_agent_hooks(settings, provider="opencode")

    assert json.loads(settings.read_text(encoding="utf-8")) == {
        "$schema": "https://opencode.ai/config.json",
        "permission": {"bash": "ask"},
    }
    assert not plugin.exists()


@pytest.mark.live_profile
def test_a_managed_opencode_turn_asking_for_approval_spools_a_named_wait(tmp_path: Path) -> None:
    """The other half of the vocabulary, and the one that carries an ask class.

    `properties.permission` was measured exactly once, as `"bash"`, so this is the assertion that
    says the value space is what the acceptance document recorded rather than what one capture
    happened to hold. The literal command must not travel with it: `patterns` and
    `metadata.command` both carry `echo measured` on the real payload, and neither is licensed.
    """
    workspace, spool, environment, command = _requirements(tmp_path)
    session_id = SessionId.new()

    _run_opencode(
        workspace, command, {**environment, SESSION_ID_VARIABLE: str(session_id)}, _APPROVAL_TURN
    )

    activities = drain_activity(spool)
    waits = [one for one in activities if one.kind is ActivityKind.NEEDS_ANSWER]
    if not waits:
        pytest.skip(
            "BLOCKED: the model answered without asking for approval, so no `permission.asked` "
            f"was emitted; kinds seen were {[one.kind.value for one in activities]}"
        )
    for wait in waits:
        assert wait.session_id == str(session_id)
        assert wait.detail is None, "an OpenCode approval carries no agent words (Codex now does)"
        assert wait.ask in {"bash", "shell"}
        assert ask_class(wait.ask) is AskClass.SHELL
    # The literal command the owner was asked to approve, from the real payload's `patterns` and
    # `metadata.command`. Asserted over every record the turn produced, not just the wait.
    rendered = json.dumps([one.detail for one in activities] + [one.ask for one in activities])
    assert "echo measured" not in rendered
