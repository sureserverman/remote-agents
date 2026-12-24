"""Asking an agent's own program for the account's limits, for every vertical that does.

`run_bounded` runs one command with exactly the environment it is given and kills all of it when
it overruns. `AskedAside` keeps such a command off its callers' clocks: the run has a thread of
its own, one at a time, a caller waits for it only so long, and an answer serves for a minute from
when it landed. The lift pass reads every provider inside 8 s
(`limit_lifts.READ_TIMEOUT_SECONDS`) and asks them at once, so a slow program costs its own
reading only.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from remote_agents.ports.agent_usage_support import _moment

#: Such an answer is a few hundred bytes. A larger output is not that answer.
MAX_OUTPUT_BYTES = 64 * 1024

#: How long a caller waits for a run in flight: inside the lift pass's read bound.
WAIT_SECONDS = 4.5

MEMO_SECONDS = 60.0

#: How long the last answer still stands in for a run that outlasts the wait. Its own time says how
#: old it is. Without it a program slower than the wait gave its figure at every other read only.
STAND_IN_SECONDS = 300.0

Runner = Callable[[tuple[str, ...], float, dict[str, str]], tuple[int, bytes, bytes]]


def plain_environment(home: Path) -> dict[str, str]:
    """All that a program asked for its limits is given of the service's environment."""
    return {"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}


def run_bounded(
    argv: tuple[str, ...], timeout: float, env: dict[str, str]
) -> tuple[int, bytes, bytes]:
    """Run one command with exactly `env`, from `/`, stdin closed, output bounded.

    In a session of its own, so an overrun kills the whole group: `subprocess.run` kills only
    the child, and a helper it started that still holds the pipes would keep the read open.
    """
    with subprocess.Popen(  # noqa: S603 -- a fixed argv on the resolved program
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd="/",
        env=env,
        start_new_session=True,
    ) as process:
        try:
            out, err = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                os.killpg(process.pid, signal.SIGKILL)
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.communicate(timeout=1.0)
            raise
    return process.returncode, out[: MAX_OUTPUT_BYTES + 1], err[: MAX_OUTPUT_BYTES + 1]


class AskedAside[T]:
    """One question asked on a thread of its own, one run at a time, remembered for a minute."""

    def __init__(self, ask: Callable[[datetime], T], *, name: str, now: object = None) -> None:
        self._ask = ask
        self._name = name
        self._now = now
        self._remembered: tuple[datetime, T] | None = None
        #: The one run in flight, if any. Held only to read and swap state, never across a run.
        self._running: threading.Thread | None = None
        self._lock = threading.Lock()

    def answer(self, *, late: T) -> T:
        """The remembered answer, or a new one. When the run outlasts the wait: the last answer
        for a few minutes, and `late` where there is none."""
        with self._lock:
            # Read under the lock, so an answer that landed meanwhile is never "from the future".
            asked_at = _moment(self._now)
            if self._remembered is not None:
                remembered_at, answer = self._remembered
                if timedelta(0) <= asked_at - remembered_at < timedelta(seconds=MEMO_SECONDS):
                    return answer
            if self._running is None:
                self._running = threading.Thread(
                    target=self._refresh, args=(asked_at,), name=self._name, daemon=True
                )
                self._running.start()
            running = self._running
        running.join(WAIT_SECONDS)
        with self._lock:
            if self._remembered is not None:
                landed_at, answer = self._remembered
                age = _moment(self._now) - landed_at
                if not running.is_alive() or age < timedelta(seconds=STAND_IN_SECONDS):
                    return answer
        return late

    def _refresh(self, asked_at: datetime) -> None:
        landed: tuple[datetime, T] | None = None
        try:
            answer = self._ask(asked_at)
            # Stamped when it landed, so a slow run is served for the whole memo.
            landed = (_moment(self._now), answer)
        finally:
            with self._lock:
                if landed is not None:
                    self._remembered = landed
                self._running = None
