"""Extra local lifecycle measurements. Run only from the candidate with a private test home."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import tempfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest
from opencode_parity import EvidenceWriter, cli_version, measured_controls

from live import test_opencode_parity as drill
from live import test_opencode_resume_control as resume
from remote_agents.adapters.agents.opencode import server as owner
from remote_agents.adapters.agents.opencode.control import OpenCodeControl
from remote_agents.adapters.tmux.profiles import build_launch_profile
from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import closed_profiles

pytestmark = pytest.mark.live_acceptance
exe = Path(shutil.which("opencode") or "")


def home_env(home):
    return {"HOME": str(home), "PATH": os.environ["PATH"], "TERM": "xterm-256color"}


async def orphan_sweep(home):
    # Reuse the real installed plugin, real tmux and local model. Run the sweeps
    # during the interval in which the original pane is absent but the ask is still live.
    results = {}

    class Observed(owner.OpenCodeServer):
        async def ensure(self, sid, folder, environment, *, live=None):
            if not hasattr(self, "first"):
                self.first = sid
                return await super().ensure(sid, folder, environment)
            control = OpenCodeControl(self, home / "activity")
            ask = await control.pending_permission(self.first)
            assert ask and await control.working(self.first) is True
            self.set_work_probe(control.working)
            await self.sweep(set(), grace=0)
            results["busy_orphan_left_running"] = (
                await control.pending_permission(self.first) == ask
            )

            async def unavailable(_):
                return None

            self.set_work_probe(unavailable)
            await self.sweep(set(), grace=0)
            results["unknown_work_held"] = await control.pending_permission(self.first) == ask
            self.set_work_probe(control.working)
            return await super().ensure(sid, folder, environment)

        async def stop(self, sid):
            if sid != self.first and self._read(sid):
                assert await OpenCodeControl(self, home / "activity").working(sid) is False
                process = self._read(sid).pid
                await self.sweep(set(), grace=0)
                results["idle_orphan_stopped"] = self._gone(process) and not list(
                    self._directory().glob("*.json")
                )
            await super().stop(sid)

    with patch.object(resume, "OpenCodeServer", Observed):
        await resume.test_a_resumed_pane_shares_the_engine_and_settles_the_ask_once(home)
    assert len(results) == 3 and all(results.values())
    return results, measured_controls(
        positive=results["idle_orphan_stopped"],
        negative=results["busy_orphan_left_running"] and results["unknown_work_held"],
    )


async def startup_and_identity(home):
    # Wait in the startup probe after the real process has answered but before publication.
    entered = asyncio.Event()
    sid = SessionId.new()

    async def hold(port, password):
        record = engine._read(sid)
        assert record and record.port == port
        if not await asyncio.to_thread(owner.probe_sync, record):
            return False
        entered.set()
        await asyncio.Future()

    engine = owner.OpenCodeServer(exe, home, home_env(home), probe=hold)
    task = asyncio.create_task(engine.ensure(sid, home))
    try:
        await asyncio.wait_for(entered.wait(), 15)
        record = engine._read(sid)
        child = engine._children[sid.value.hex]
        assert record and child.pid == record.pid and engine._still_ours(record)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("startup cancellation lost")
        await asyncio.wait_for(child.wait(), 10)
        reaped = child.returncode is not None and engine._gone(record.pid)
        clean = not engine._path(sid).exists() and sid.value.hex not in engine._children
        assert reaped and clean
        for path in engine._directory().iterdir():
            assert record.password.encode() not in path.read_bytes()
        engine.probe = None
        assert await engine.ensure(sid, home)
        active = engine._read(sid)
        assert active and engine._still_ours(active)
        sibling = SessionId.new()
        engine._path(sibling).write_text("{")
        try:
            await engine.stop(sid)
            held = engine._read(sid) == active and engine._still_ours(active)
            assert held
        finally:
            engine._path(sibling).unlink()
        await engine.sweep(None, grace=0)
        inventory_held = engine._read(sid) == active and engine._still_ours(active)
        assert inventory_held
        # Simulate PID reuse by changing only the recorded start time. The process is
        # still our real disposable test process. Keep a reference for verified cleanup.
        recycled = replace(active, start_time=active.start_time - 1)
        assert not await engine._terminate(recycled)
        reused_held = engine._still_ours(active)
        assert reused_held
        # Force a change exactly between generation checks, trapping only the signals
        # of this adapter. Do not issue a signal to an unverified process.
        native = owner.os
        attempted = []

        class Signals:
            def __getattr__(self, name):
                return getattr(native, name)

            def kill(self, pid, kind):
                if kind == 0:
                    return native.kill(pid, 0)
                assert pid == active.pid
                attempted.append(kind)

        identity = owner.process_identity(active.pid)
        assert identity

        def changing(pid):
            return replace(identity, created=identity.created + 1) if attempted else identity

        engine.stop_timeout = 0.02
        with patch.object(owner, "os", Signals()), patch.object(engine, "_identity", changing):
            assert not await engine._terminate(active)
        changed_held = attempted == [owner.signal.SIGTERM] and engine._still_ours(active)
        assert changed_held
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await engine.stop(sid)
    assert engine._gone(active.pid) and not list(engine._directory().glob("*.json"))
    return {
        "lifecycle.interrupted_start": (
            {
                "failed_start_reaped": reaped,
                "no_child_or_credential_left": clean,
                "unverified_record_held": held,
            },
            measured_controls(positive=reaped and clean, negative=held),
        ),
        "lifecycle.pid_reuse_and_inventory_failure": (
            {
                "reused_pid_not_signalled": reused_held,
                "changing_process_not_killed": changed_held,
                "inventory_failure_no_sweep": inventory_held,
            },
            measured_controls(
                positive=engine._gone(active.pid),
                negative=changed_held and reused_held and inventory_held,
            ),
        ),
    }


async def standalone(home):
    import threading
    from http.server import ThreadingHTTPServer

    model = drill._Model()
    server = ThreadingHTTPServer(("127.0.0.1", 0), model.handler())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    drill._settings(home, server.server_port)
    definition = next(p for p in closed_profiles() if str(p.profile_id) == "opencode")
    launch = build_launch_profile(
        definition, exe, SessionId.new(), home_env(home), version=drill.VERSION
    )
    assert "--standalone" in launch.argv and "--server" not in launch.argv

    def tmux(*args):
        return subprocess.run(
            ["tmux", "-S", str(home / "standalone.sock"), *args],
            env=launch.environment,
            cwd=home,
            capture_output=True,
            text=True,
            timeout=10,
        )

    try:
        assert tmux("new-session", "-d", "-x", "100", "-y", "30", *launch.argv).returncode == 0
        pid = int(tmux("display-message", "-p", "#{pane_pid}").stdout)

        async def shows(text):
            return text in tmux("capture-pane", "-p").stdout

        await drill._wait(lambda: shows("Ask anything"), timeout=20, why="standalone missing")
        await asyncio.sleep(1)
        assert tmux("send-keys", "alpha", "Enter").returncode == 0
        await drill._wait(lambda: shows("alpha done"), timeout=12, why="no standalone reply")
    finally:
        tmux("kill-server")
        server.shutdown()
        server.server_close()
    await drill._wait(
        lambda: asyncio.sleep(0, result=not Path(f"/proc/{pid}").exists()),
        timeout=10,
        why="client survived teardown",
    )
    return any("alpha" in item for item in model.seen) and tmux("list-sessions").returncode != 0


async def test_real_start_sweep_and_teardown():
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1" or not shutil.which("opencode"):
        pytest.skip("requires installed OpenCode")
    version = cli_version(exe)
    assert version == drill.VERSION
    with tempfile.TemporaryDirectory(prefix="ra-extra-") as folder:
        root = Path(folder)
        first, second, third = root / "one", root / "two", root / "three"
        for directory in (first, second, third):
            directory.mkdir(mode=0o700)
        (first / ".config/opencode").mkdir(parents=True)
        (first / ".config/opencode/service.json").write_text('{"disabled":true}')
        results = await startup_and_identity(first)
        results["lifecycle.orphan_sweep"] = await orphan_sweep(second)
        fallback = await standalone(third)
        held = results["lifecycle.interrupted_start"][0]["unverified_record_held"]
        cleaned = results["lifecycle.orphan_sweep"][0]["idle_orphan_stopped"]
        results["lifecycle.fallback_and_verified_cleanup"] = (
            {
                "standalone_fallback": fallback,
                "owned_unverified_held": held,
                "verified_cleanup": cleaned,
            },
            measured_controls(positive=fallback and cleaned, negative=held),
        )
    if output := os.environ.get("RA_OPENCODE_PARITY_EVIDENCE"):
        writer = EvidenceWriter(Path(output), cli=version)
        for name, (facts, controls) in results.items():
            writer.write(name, "host", facts, controls=controls)
