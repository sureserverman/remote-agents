"""Run one screen check: start an agent in a throwaway home and read its screens, pressing no Enter.

An agent update can change its screen so no pattern reads it, and then every message to it is
refused (Codex 0.174, 2026-12-04). This starts the installed agent where it can touch nothing of
the owner's -- a 0700 folder holding its own home and project, `env -i` with only the variables
named below, a tmux server of its own started with no configuration -- and reads three screens
with the very checks the relay and the binder make before they press `Enter`:

1. idle: `classify` reads IDLE.
2. draft: a fixed text typed key by key, which `enter_refusal` accepts.
3. shell (where the recipe asks): a fresh start, then a `!` line pasted bracketed, which
   `shell_line_refusal` accepts.

`Enter` is never pressed, so no turn runs and no key is ever sent anywhere. Every tmux call is
bounded, and the server, its socket file and the run folder are removed at the end; a FAIL
first copies its captures to `<root>/<profile>-<version>/` for the owner to read.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shlex
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path

from remote_agents.adapters.tmux.composer import (
    PaneState,
    classify,
    enter_refusal,
    shell_line_refusal,
    unstyled,
)
from remote_agents.adapters.tmux.profiles import probe_profiles
from remote_agents.domain.profiles import closed_profiles
from remote_agents.ports.provider_descriptor import ProviderDescriptor
from remote_agents.ports.screen_check import (
    NO_RECIPE,
    InstalledAgent,
    ScreenCheck,
    ScreenCheckOutcome,
    ScreenCheckRecord,
    ScreenCheckResult,
)

_LOG = logging.getLogger(__name__)

#: What step 2 types. Plain words: no `/`, `!`, `?` or `@`, each of which opens a menu or a mode
#: in some agent.
DRAFT_TEXT = "remote agents screen check"
#: What step 3 pastes, the way the thread binder pastes its own `!` line.
SHELL_LINE = "!" + shlex.join(["true", "remote-agents", "screen", "check"])

_TMUX_SECONDS = 5
_WIDTH, _HEIGHT = 120, 40
_SESSION = "check"
#: The tmux server's whole configuration. A dead pane stays, so an agent that exits at once
#: leaves the screen it died on to be read and kept; no status line takes a row from the agent.
_TMUX_CONF = "set -g remain-on-exit on\nset -g status off\n"
_SAFE_VERSION = re.compile(r"[^A-Za-z0-9._-]+")


class _Failed(Exception):
    def __init__(self, step: str, reason: str) -> None:
        super().__init__(reason)
        self.step = step
        self.reason = reason


class TmuxScreenChecker:
    """Runs one check at a time; `root` is `$XDG_STATE_HOME/remote-agents/screen-checks`."""

    def __init__(
        self,
        root: Path,
        *,
        tmux: str = "tmux",
        idle_seconds: float = 60.0,
        step_seconds: float = 10.0,
        poll_seconds: float = 0.5,
        key_seconds: float = 0.05,
    ) -> None:
        self._root = root
        self._tmux = tmux
        self._idle_seconds = idle_seconds
        self._step_seconds = step_seconds
        self._poll_seconds = poll_seconds
        self._key_seconds = key_seconds

    def check(
        self, descriptor: ProviderDescriptor, executable: Path, version: str
    ) -> ScreenCheckResult:
        recipe = descriptor.screen_check
        if recipe is None:
            return ScreenCheckResult(ScreenCheckOutcome.NOT_CHECKED, NO_RECIPE)
        if descriptor.composer is None:
            return ScreenCheckResult(ScreenCheckOutcome.NOT_CHECKED, "declares no composer")
        self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
        run = Path(tempfile.mkdtemp(prefix="run-", dir=self._root))
        server = _Server(self._tmux, f"ra-screen-check-{secrets.token_hex(4)}", run)
        try:
            home, project, captures = run / "home", run / "project", run / "captures"
            for folder in (home, project, captures):
                folder.mkdir(mode=0o700)
            _write_files(recipe, home, project)
            argv = _agent_argv(recipe, executable, home, project)
            try:
                self._steps(server, descriptor, recipe, argv, project, captures)
            except _Failed as failure:
                kept = self._keep(captures, descriptor, version, failure)
                return ScreenCheckResult(
                    ScreenCheckOutcome.FAIL, failure.reason, failure.step, kept
                )
            return ScreenCheckResult(ScreenCheckOutcome.PASS)
        finally:
            server.remove()
            shutil.rmtree(run, ignore_errors=True)

    def _steps(
        self,
        server: _Server,
        descriptor: ProviderDescriptor,
        recipe: ScreenCheck,
        argv: list[str],
        project: Path,
        captures: Path,
    ) -> None:
        server.start(argv, project)
        self._await(
            server,
            captures,
            "idle",
            self._idle_seconds,
            lambda capture, title: classify(capture, descriptor, title) is PaneState.IDLE,
            "never showed an empty composer",
        )
        for key in DRAFT_TEXT:
            server.tmux("send-keys", "-t", _SESSION, "-l", key)
            time.sleep(self._key_seconds)
        self._await(
            server,
            captures,
            "draft",
            self._step_seconds,
            lambda capture, _title: enter_refusal(capture, descriptor, DRAFT_TEXT) is None,
            "did not show the typed draft as one that may be sent",
        )
        if not recipe.shell:
            return
        server.restart(argv, project)
        self._await(
            server,
            captures,
            "shell",
            self._idle_seconds,
            lambda capture, title: classify(capture, descriptor, title) is PaneState.IDLE,
            "never showed an empty composer on its second start",
        )
        server.paste(SHELL_LINE)
        self._await(
            server,
            captures,
            "shell",
            self._step_seconds,
            lambda capture, _title: shell_line_refusal(capture, descriptor, SHELL_LINE) is None,
            "did not show the pasted `!` line in shell mode",
        )

    def _await(
        self,
        server: _Server,
        captures: Path,
        step: str,
        seconds: float,
        reads: Callable[[str, str], bool],
        failure: str,
    ) -> None:
        deadline = time.monotonic() + seconds
        while True:
            capture = server.tmux("capture-pane", "-p", "-e", "-t", _SESSION)
            title = server.tmux("display-message", "-p", "-t", _SESSION, "#{pane_title}")
            _save(captures, step, capture)
            if reads(capture, title.rstrip("\n")):
                return
            if server.tmux("display-message", "-p", "-t", _SESSION, "#{pane_dead}").strip() == "1":
                # Read again, scroll-back included: tmux 3.4 scrolls a dead pane's screen to draw
                # "Pane is dead" at its foot, which pushes the agent's last words off the screen
                # (measured 2026-12-06: `echo hi; sleep 0.3` left only the notice on screen).
                _save(
                    captures,
                    step,
                    server.tmux("capture-pane", "-p", "-e", "-S", "-", "-t", _SESSION),
                )
                raise _Failed(step, "the agent exited")
            if time.monotonic() >= deadline:
                raise _Failed(step, f"{failure} within {seconds:g} s")
            time.sleep(self._poll_seconds)

    def _keep(
        self, captures: Path, descriptor: ProviderDescriptor, version: str, failure: _Failed
    ) -> Path | None:
        kept = self._root / f"{descriptor.profile_id}-{_SAFE_VERSION.sub('_', version)}"
        try:
            shutil.rmtree(kept, ignore_errors=True)
            shutil.copytree(captures, kept)
            (kept / "result.txt").write_text(
                f"step: {failure.step}\nreason: {failure.reason}\n", encoding="utf-8"
            )
        except OSError:
            _LOG.exception("could not keep the screen-check captures in %s", kept)
            return None
        return kept


class _Server:
    """A tmux server of the check's own, configured by nothing but `_TMUX_CONF`."""

    def __init__(self, tmux: str, name: str, run: Path) -> None:
        self._tmux = tmux
        self._name = name
        self._conf = run / "tmux.conf"
        self._conf.write_text(_TMUX_CONF, encoding="utf-8")
        self._socket: Path | None = None
        # The client never inherits the caller's tmux: a `TMUX` variable would point it at the
        # server the caller runs in.
        self._environment = {
            key: value for key, value in os.environ.items() if key not in ("TMUX", "TMUX_PANE")
        }

    def tmux(self, *argv: str, data: str | None = None) -> str:
        completed = subprocess.run(
            [self._tmux, "-u", "-L", self._name, "-f", str(self._conf), *argv],
            input=data,
            capture_output=True,
            text=True,
            timeout=_TMUX_SECONDS,
            env=self._environment,
            check=False,
        )
        if completed.returncode != 0:
            raise _Failed("idle", f"tmux {argv[0]} failed: {completed.stderr.strip()}")
        return completed.stdout

    def start(self, argv: list[str], project: Path) -> None:
        self.tmux(
            "new-session", "-d", "-s", _SESSION, "-x", str(_WIDTH), "-y", str(_HEIGHT),
            "-c", str(project), *argv,
        )  # fmt: skip
        self._socket = Path(self.tmux("display-message", "-p", "#{socket_path}").strip())

    def restart(self, argv: list[str], project: Path) -> None:
        self.tmux("kill-session", "-t", _SESSION)
        self.remove()
        self.start(argv, project)

    def paste(self, text: str) -> None:
        buffer = "ra-screen-check"
        self.tmux("load-buffer", "-b", buffer, "-", data=text)
        self.tmux("paste-buffer", "-d", "-p", "-r", "-b", buffer, "-t", _SESSION)

    def remove(self) -> None:
        try:
            subprocess.run(
                [self._tmux, "-L", self._name, "kill-server"],
                capture_output=True,
                timeout=_TMUX_SECONDS,
                env=self._environment,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            _LOG.exception("could not stop the screen-check tmux server %s", self._name)
        # tmux 3.4 leaves its socket file behind after `kill-server`.
        if self._socket is not None:
            self._socket.unlink(missing_ok=True)


def _fill(text: str, home: Path, project: Path) -> str:
    return text.replace("{home}", str(home)).replace("{project}", str(project))


def _write_files(recipe: ScreenCheck, home: Path, project: Path) -> None:
    for relative, contents in recipe.files.items():
        path = (home / relative).resolve()
        if not path.is_relative_to(home.resolve()):
            raise ValueError(f"a screen-check file outside its home: {relative}")
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_text(_fill(contents, home, project), encoding="utf-8")
        path.chmod(0o600)


def _agent_argv(recipe: ScreenCheck, executable: Path, home: Path, project: Path) -> list[str]:
    """`env -i` and only what the agent needs: its folders all point into the throwaway home."""
    path = os.pathsep.join([str(executable.parent), os.environ.get("PATH", os.defpath)])
    environment = {
        "PATH": path,
        "TERM": "xterm-256color",
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        **{name: _fill(value, home, project) for name, value in recipe.environment.items()},
    }
    return [
        "env",
        "-i",
        *(f"{name}={value}" for name, value in environment.items()),
        str(executable),
        *(_fill(argument, home, project) for argument in recipe.arguments),
    ]


def _save(captures: Path, step: str, capture: str) -> None:
    (captures / f"{step}.ansi").write_text(capture, encoding="utf-8")
    (captures / f"{step}.txt").write_text(unstyled(capture), encoding="utf-8")


#: The version number in a `--version` line: `codex-cli 0.174.0`, `2.1.337 (Claude Code)`.
_VERSION_NUMBER = re.compile(r"\d+(?:\.\d+)+[\w.+-]*")


def installed_agents(
    resolve: Callable[[str], Path | None],
    *,
    run_version: Callable[[tuple[str, ...]], str] | None = None,
) -> dict[str, InstalledAgent]:
    """Each curated agent found by `resolve`, with the version number its `--version` prints.

    Blocking (each probe is bounded at 5 s); an agent not found, or whose version cannot be
    read, is left out, and so is not checked."""
    found: dict[str, InstalledAgent] = {}
    for definition in closed_profiles():
        executable = resolve(definition.executable)
        if executable is None:
            continue
        (probed,) = probe_profiles(
            (definition,), resolve=lambda _name, path=executable: path, run_version=run_version
        )
        if probed.version is not None:
            number = _VERSION_NUMBER.search(probed.version)
            version = probed.version if number is None else number.group(0)
            found[str(definition.profile_id)] = InstalledAgent(executable, version)
    return found


class JsonScreenCheckLedger:
    """`ports.screen_check.ScreenCheckLedger` in one JSON file, written whole and replaced."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> Mapping[str, ScreenCheckRecord]:
        try:
            document = json.loads(self._path.read_text(encoding="utf-8"))
            return {
                profile: ScreenCheckRecord(
                    profile=profile,
                    agent_version=entry["agent_version"],
                    remote_agents_version=entry["remote_agents_version"],
                    outcome=ScreenCheckOutcome(entry["outcome"]),
                    checked_at=datetime.fromisoformat(entry["checked_at"]),
                    reason=entry.get("reason"),
                    step=entry.get("step"),
                    captures=entry.get("captures"),
                )
                for profile, entry in document.items()
            }
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            # Unreadable is the same as empty: every agent is checked again, which is the safe
            # side of a lost record.
            _LOG.warning("the screen-check record %s is unreadable; starting afresh", self._path)
            return {}

    def write(self, record: ScreenCheckRecord) -> None:
        records = dict(self.read())
        records[record.profile] = record
        document = {
            profile: {
                "agent_version": entry.agent_version,
                "remote_agents_version": entry.remote_agents_version,
                "outcome": entry.outcome.value,
                "checked_at": entry.checked_at.isoformat(),
                "reason": entry.reason,
                "step": entry.step,
                "captures": entry.captures,
            }
            for profile, entry in records.items()
        }
        self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = self._path.with_name(f".{self._path.name}.{secrets.token_hex(4)}")
        temporary.write_text(json.dumps(document, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(temporary, self._path)
