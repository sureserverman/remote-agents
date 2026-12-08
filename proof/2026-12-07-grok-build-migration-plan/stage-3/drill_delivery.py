"""Stage 3 gate drill: signed-in Grok 2.0.13, two managed panes and one unmanaged, real pipeline.

Usage: .venv/bin/python <this> <scratch dir>

The owner's login is bound read-only into a disposable HOME (DEC-145); its stat is compared
before and after. Prints allowlisted facts only: event kinds, pane labels, relay outcomes and
marker counts in each pane's scrollback. No answer text, transcript or credential.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from remote_agents.adapters.agents.registry import (
    install_agent_hooks,
    profile_composers,
    profile_trust_dialogs,
)
from remote_agents.adapters.agents.turn_markers import FileTurnMarkers
from remote_agents.adapters.sqlite.database import open_database, open_ui_database
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.adapters.sqlite.queued_prompt_store import SQLiteQueuedPromptStore
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner, LaunchProfile, TmuxTerminal
from remote_agents.application.activity import drain_activity
from remote_agents.application.prompt_relay import PromptRelay
from remote_agents.composition.service import _retry_waiting_messages
from remote_agents.domain.cli_generation import CliGeneration
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_activity import ActivityKind

GROK = "/tmp/ra-grok-run.Hh0tXHLw/grok"
OWNER_AUTH = Path.home() / ".grok" / "auth.json"
PROJECT = ProjectId("drill")
PROFILE = ProfileId("cursor-agent")
SCRATCH = Path(sys.argv[1]).resolve()
SOCKET = f"remote-agents-test-drill-{uuid4().hex[:8]}"
LOG: list[str] = []


def say(line: str) -> None:
    stamp = time.strftime("%H:%M:%S")
    LOG.append(f"{stamp} {line}")
    print(f"{stamp} {line}", flush=True)


def auth_stat() -> tuple[int, int, int]:
    s = OWNER_AUTH.stat()
    return (s.st_ino, s.st_size, s.st_mtime_ns)


def tmux(*args: str) -> str:
    return subprocess.run(
        ("tmux", "-L", SOCKET, *args), capture_output=True, text=True, check=False
    ).stdout


def scrollback(target: str) -> str:
    return tmux("capture-pane", "-p", "-J", "-S", "-", "-t", target)


class Drill:
    def __init__(self) -> None:
        self.home = SCRATCH / "home"
        (self.home / ".grok" / "hooks").mkdir(parents=True)
        (self.home / ".grok" / "auth.json").touch(mode=0o600)
        self.workspace = SCRATCH / "workspace"
        self.workspace.mkdir()
        self.spool = SCRATCH / "activity"
        self.spool.mkdir(mode=0o700)
        install_agent_hooks(
            self.home / ".grok" / "hooks" / "remote-agents.json",
            provider="grok",
            activity_directory=self.spool,
        )
        self.markers = FileTurnMarkers(self.spool)
        self.domain = open_database(SCRATCH / "sessions.sqlite3", migrations=MIGRATIONS)
        self.ui = open_ui_database(SCRATCH / "ui.sqlite3")
        self.sessions = SQLiteSessionStore(self.domain)
        self.ids = {"A": SessionId.new(), "B": SessionId.new()}
        self.label = {str(v): k for k, v in self.ids.items()}
        self.completions: list[str] = []
        self.told: list[tuple[str, str, str | None]] = []

    def argv(self) -> tuple[str, ...]:
        return (
            "/usr/bin/bwrap",
            "--dev-bind", "/", "/",
            "--ro-bind", str(OWNER_AUTH), str(self.home / ".grok" / "auth.json"),
            "--chdir", str(self.workspace),
            "--", GROK,
        )  # fmt: skip

    def environment(self, session: str | None) -> dict[str, str]:
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(self.home),
            "LANG": "C.UTF-8",
            "TERM": "xterm-256color",
            "GROK_CLAUDE_HOOKS_ENABLED": "0",
        }
        if session is not None:
            env["REMOTE_AGENTS_SESSION_ID"] = session
        return env

    def terminal(self, session: str) -> TmuxTerminal:
        async def generation_of(_session_id: SessionId) -> CliGeneration:
            return CliGeneration.GROK

        profile = LaunchProfile(
            "/usr/bin/bwrap",
            self.argv(),
            self.environment(session),
            "[unified]",
            graceful_keys=("/quit", "Enter", "Enter"),
        )
        return TmuxTerminal(
            TmuxGateway(SOCKET, AsyncTmuxRunner(), intent_directory=SCRATCH / "intents"),
            {PROJECT: self.workspace},
            {PROFILE: profile},
            startup_timeout=30.0,
            composers=profile_composers(),
            trust_dialogs=profile_trust_dialogs(),
            generation_of=generation_of,
            turn_markers=self.markers,
        )

    def target(self, label: str) -> str:
        return "=drill-u:" if label == "U" else f"=ra-{self.ids[label]}:"

    async def screen_has(self, label: str, needle: str, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if needle in tmux("capture-pane", "-p", "-t", self.target(label)):
                return True
            await asyncio.sleep(0.3)
        return False

    async def trust_and_ready(self, label: str) -> None:
        if await self.screen_has(label, "Do you trust", 20):
            tmux("send-keys", "-t", self.target(label), "y")
        if not await self.screen_has(label, "❯", 20):
            raise SystemExit(f"BLOCKED: {label} never reached its composer")
        screen = tmux("capture-pane", "-p", "-t", self.target(label))
        if "Choose a sign-in method" in screen or "Sign in" in screen:
            raise SystemExit(f"BLOCKED: {label} is signed out")
        await asyncio.sleep(1.0)
        say(f"{label}: ready, signed in")

    async def start(self) -> None:
        for label, session_id in self.ids.items():
            launched = await self.terminal(str(session_id)).launch(session_id, PROJECT, PROFILE)
            assert launched.live, label
            await self.sessions.save(
                SessionRecord(
                    session_id,
                    PROJECT,
                    PROFILE,
                    SessionDisplayIdentity("drill", "cursor-agent", "regular", 1),
                    SessionState.RUNNING,
                    datetime.now(UTC),
                )
            )
        env = " ".join(f"{k}={v}" for k, v in self.environment(None).items())
        tmux(
            "new-session", "-d", "-s", "drill-u", "-x", "100", "-y", "30", "-c",
            str(self.workspace), f"env -i {env} {' '.join(self.argv())}",
        )  # fmt: skip
        for label in ("A", "B", "U"):
            await self.trust_and_ready(label)
        self.relay = PromptRelay(
            self.terminal(str(self.ids["A"])),
            SQLiteQueuedPromptStore(self.ui),
            self.sessions,
            queues_for=lambda profile: profile == PROFILE,
            turn_markers=self.markers,
        )

        async def announce(session_id, result):
            reason = None if result.reason is None else str(result.reason)
            self.told.append((self.label.get(session_id, "?"), str(result.outcome), reason))
            say(f"relay -> {self.label.get(session_id, '?')}: {result.outcome} {reason}")

        self.composition = SimpleNamespace(
            prompt_relay=self.relay,
            relay_notice_flush=None,
            relay_rechecks={},
            relay_announcer=announce,
        )

    async def drain_forever(self) -> None:
        while True:
            activities = list(drain_activity(self.spool))
            for a in activities:
                label = self.label.get(a.session_id, "UNKNOWN")
                say(f"drained: {label} {a.kind}")
                if a.kind is ActivityKind.COMPLETED:
                    self.completions.append(label)
            await _retry_waiting_messages(self.composition, activities)
            await asyncio.sleep(0.3)

    async def submit(self, label: str, text: str) -> str:
        result = await self.relay.submit(self.ids[label], text)
        say(f"submit {label}: {result.outcome} {result.reason}")
        return str(result.outcome)

    async def wait_completions(self, label: str, count: int, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.completions.count(label) >= count:
                return True
            await asyncio.sleep(0.3)
        return False

    def composer_text(self, label: str) -> bool:
        """Whether the last composer row holds anything after the prompt sign."""
        rows = [r for r in tmux("capture-pane", "-p", "-t", self.target(label)).splitlines()]
        rows = [r for r in rows if "\u276f" in r]
        if not rows:
            return False
        after = rows[-1].split("\u276f", 1)[1].replace("\u2502", "").strip()
        return bool(after)

    def marker_counts(self, marker: str) -> dict[str, int]:
        return {label: scrollback(self.target(label)).count(marker) for label in ("A", "B", "U")}


SLOW = "Write the integers from 1 to 1500 separated by single spaces, with no other text. Use no tools."


async def main() -> int:
    before = auth_stat()
    drill = Drill()
    try:
        await drill.start()
        drainer = asyncio.create_task(drill.drain_forever())

        say("== 1. delivery: queue for A while it works; B finishes; then A finishes")
        assert await drill.submit("A", SLOW) == "sent"
        busy = await drill.screen_has("A", "[stop]", 20)
        say(f"A busy on screen: {busy}")
        assert await drill.submit("A", "drill-marker-1: reply with only the word ack") == "queued"
        assert await drill.submit("B", "Reply with only the word ok. Use no tools.") == "sent"
        say(f"B completed: {await drill.wait_completions('B', 1, 90)}")
        say(f"A completions when B completed: {drill.completions.count('A')}")
        say(f"A still pending after B: {drill.relay.pending(drill.ids['A']) is not None}")
        say(f"marker-1 counts after B: {drill.marker_counts('drill-marker-1')}")
        say(f"A first turn completed: {await drill.wait_completions('A', 1, 180)}")
        say(f"A delivered turn completed: {await drill.wait_completions('A', 2, 120)}")
        say(f"A pending after delivery: {drill.relay.pending(drill.ids['A']) is not None}")
        say(f"marker-1 counts: {drill.marker_counts('drill-marker-1')}")

        say("== 2. unmanaged pane U runs a turn: no record")
        tmux("send-keys", "-t", drill.target("U"), "-l", "Reply with only the word ok. Use no tools.")
        await asyncio.sleep(0.5)
        tmux("send-keys", "-t", drill.target("U"), "Enter")
        await drill.screen_has("U", "[stop]", 15)
        await asyncio.sleep(15)
        say(f"U ran its turn (prompt in scrollback): {drill.marker_counts('only the word ok')['U'] >= 1}")
        say(f"completions so far: {drill.completions}")

        say("== 3. cancellation: queue for A, Ctrl+C its turn")
        assert await drill.submit("A", SLOW) == "sent"
        say(f"A busy on screen: {await drill.screen_has('A', '[stop]', 20)}")
        assert await drill.submit("A", "drill-marker-2: reply with only the word ack") == "queued"
        a_before = drill.completions.count("A")
        tmux("send-keys", "-t", drill.target("A"), "C-c")
        await asyncio.sleep(10)
        say(f"A completions added by the cancel: {drill.completions.count('A') - a_before}")
        say(f"A pending after cancel: {drill.relay.pending(drill.ids['A']) is not None}")
        say(f"marker-2 counts after cancel: {drill.marker_counts('drill-marker-2')}")

        say("== 4. idle quit of A with the message still queued")
        say(f"A composer holds text after the cancel: {drill.composer_text('A')}")
        if drill.composer_text("A"):
            tmux("send-keys", "-t", drill.target("A"), "C-c")
            await asyncio.sleep(1.5)
            say(f"A composer holds text after clearing: {drill.composer_text('A')}")
        tmux("send-keys", "-t", drill.target("A"), "C-d")
        await asyncio.sleep(0.4)  # measured: the second press must follow the notice promptly
        tmux("send-keys", "-t", drill.target("A"), "C-d")
        await asyncio.sleep(8)
        dead = tmux("list-panes", "-t", drill.target("A"), "-F", "#{pane_dead}").strip()
        say(f"A pane exited: {dead in ('', '1')} (pane_dead={dead or 'session gone'})")
        say(f"A completions added by the quit: {drill.completions.count('A') - a_before}")
        say(f"A pending after quit: {drill.relay.pending(drill.ids['A']) is not None}")
        say(f"marker-2 counts in B and U: {drill.marker_counts('drill-marker-2')}")
        say(f"relay announcements: {drill.told}")
        say(f"all completions: {drill.completions}")
        drainer.cancel()
    finally:
        for label in ("A", "B", "U"):
            tmux("kill-session", "-t", drill.target(label).rstrip(":"))
        drill.domain.close()
        drill.ui.close()
        say(f"owner login unchanged: {auth_stat() == before}")
        (SCRATCH / "drill.log").write_text("\n".join(LOG) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
