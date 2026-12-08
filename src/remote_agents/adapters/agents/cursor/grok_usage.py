"""Grok Build's plan usage, asked of Grok's own CLI: `cursor-agent usage --json` (OD-1).

After the channel switch `cursor-agent` runs Grok Build, and nothing renews the Cursor CLI's
login that `usage_api` sends (measured 2026-12-08, stage-4 Premise 3). Grok prints the same
account's month itself: on 2.0.13 `grok usage --json` answered `status`, `plan`, `period`
(`monthly`), `usedPercent`, `resetsAt` (ISO, `Z`), `payAsYouGo` and `partialFailure`, with
the same figure and reset, to the second, as the Cursor API (Premise 2). It states no pool
split, so this reading has none.

**This reader reads no credential and sends nothing itself.** Grok's CLI uses its own login
with its own server; this project only runs the program and reads what it prints. That is
not DEC-110's "never refreshes the token": Grok's CLI may renew its own login while it runs,
as it does whenever the owner runs it. The program runs with `HOME`, a fixed `PATH` and
`LANG` and nothing else of the service's environment, from `/`, with stdin closed, in a
process group of its own that is killed whole when it overruns.

**Only a program that says it is Grok is asked.** `cursor-agent` is found on the service's
`PATH` and resolved on each run; `<that file> --version` must print `grok <semver>`, the line
`generation.read_process_generation` checks a pane by. Legacy Cursor has no `usage` command,
and asked for one the word could be taken as a prompt. Anything that is not Grok is `None`:
not applicable here, and the Cursor answer stands. Both commands run the one resolved file,
so a switch in between cannot put the second command to another program.

**Every failure is `UNREADABLE`, never an invented window, and `limits` never raises.** A
signed-out Grok (`Error: Not signed in.`, exit 1) also carries `LimitsNote.SIGN_IN`: after
the switch, signing in to `cursor-agent` signs Grok in, which is what this reading needs. A
cycle that has already ended is `NO_READING`. Every answer is stamped `"Grok usage"`
(DEC-061), and a reading is `live`: Grok asked its server when the command ran.

**At most one run a minute, whatever the answer** -- `None` included, so a legacy alias is
not probed on every redraw -- and callers arriving together share one run.

**A caller waits for a run at most `_WAIT_SECONDS`.** The run happens on a thread of its own,
one at a time; a caller that outwaits it gets `UNREADABLE`, and the run's answer is
remembered for the next read when it lands. The lift pass reads every provider inside 8 s
(`limit_lifts.READ_TIMEOUT_SECONDS`), so a slow Grok must cost its own reading only.
"""

from __future__ import annotations

import contextlib
import os
import re
import signal
import subprocess
import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

from remote_agents.adapters.agents.executables import resolve_profile_executable
from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import AgentLimits, LimitsAbsence, LimitsNote
from remote_agents.ports.agent_usage_support import _instant, _loads, _moment, _window

#: The alias the profile launches (`domain.profiles`), which the switch points at Grok.
_ALIAS = "cursor-agent"

#: What Grok's `--version` prints first; `generation._GROK_VERSION`'s pattern.
_GROK_VERSION = re.compile(r"grok \d+\.\d+\.\d+(?: \(|$)")

#: The sentence a signed-out Grok prints on stderr (2.0.13, 2026-12-08).
_SIGNED_OUT = b"Not signed in"

#: Each command's own bound, on the run's thread. `usage` measured 3.7-4.2 s on a cold isolated
#: home; `--version` 0.1 s (Grok) and 0.45 s (legacy Cursor).
_VERSION_SECONDS = 2.0
_USAGE_SECONDS = 15.0

#: How long a caller waits for a run in flight: inside the lift pass's 8 s read bound with room
#: for the Cursor API read before it.
_WAIT_SECONDS = 4.5

#: The answer is a few hundred bytes. A larger output is not that answer.
_MAX_OUTPUT_BYTES = 64 * 1024

_MEMO_SECONDS = 60.0

_STAMP = "Grok usage"

#: Grok's period names and the window label this project renders. Only the measured one.
_PERIODS = {"monthly": "month"}

Runner = Callable[[tuple[str, ...], float, dict[str, str]], tuple[int, bytes, bytes]]


def _locate(home: Path) -> str | None:
    """The file a `cursor-agent` launch would run (`resolve_profile_executable`), realpath'd
    once so `--version` and `usage` run the same file."""
    found = resolve_profile_executable(_ALIAS, home)
    return os.path.realpath(found) if found is not None else None


def _run(argv: tuple[str, ...], timeout: float, env: dict[str, str]) -> tuple[int, bytes, bytes]:
    """Run one command with exactly `env`, from `/`, stdin closed, output bounded.

    In a session of its own, so an overrun kills the whole group: `subprocess.run` kills only
    the child, and a helper it started that still holds the pipes would keep the read open.
    """
    with subprocess.Popen(  # noqa: S603 -- a fixed argv on the resolved alias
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
    return process.returncode, out[: _MAX_OUTPUT_BYTES + 1], err[: _MAX_OUTPUT_BYTES + 1]


class _Fault(Exception):
    def __init__(self, *, sign_in: bool = False) -> None:
        super().__init__()
        self.sign_in = sign_in


class GrokUsageReader:
    """Ask Grok's CLI for the plan's month, or answer `None` when the alias is not Grok."""

    profiles = frozenset({ProfileId("cursor-agent")})

    limits_profile = ProfileId("cursor-agent")

    def __init__(
        self,
        *,
        home: Path | None = None,
        locate: Callable[[], str | None] | None = None,
        run: Runner | None = None,
        now: object = None,
    ) -> None:
        self._home = home if home is not None else Path.home()
        self._locate = locate if locate is not None else partial(_locate, self._home)
        self._run = run if run is not None else _run
        self._now = now
        self._remembered: tuple[datetime, AgentLimits | None] | None = None
        #: The one run in flight, if any. Held only to read and swap state, never across a run.
        self._running: threading.Thread | None = None
        self._lock = threading.Lock()

    def limits(self) -> AgentLimits | None:
        with self._lock:
            # Read under the lock, so an answer that landed meanwhile is never "from the future".
            asked_at = _moment(self._now)
            if self._remembered is not None:
                remembered_at, answer = self._remembered
                if timedelta(0) <= asked_at - remembered_at < timedelta(seconds=_MEMO_SECONDS):
                    return answer
            if self._running is None:
                self._running = threading.Thread(
                    target=self._refresh, args=(asked_at,), name="grok-usage", daemon=True
                )
                self._running.start()
            running = self._running
        running.join(_WAIT_SECONDS)
        with self._lock:
            if not running.is_alive() and self._remembered is not None:
                return self._remembered[1]
        return AgentLimits(
            self.limits_profile, absence=LimitsAbsence.UNREADABLE, stale_source=_STAMP
        )

    def _refresh(self, asked_at: datetime) -> None:
        answered = False
        answer: AgentLimits | None = None
        try:
            answer = self._ask(asked_at)
            answered = True
        finally:
            with self._lock:
                if answered:
                    # Stamped when it landed, so a slow run is served for the whole memo.
                    self._remembered = (_moment(self._now), answer)
                self._running = None

    def _ask(self, asked_at: datetime) -> AgentLimits | None:
        env = {"HOME": str(self._home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
        try:
            program = self._locate()
            if program is None or not self._is_grok(program, env):
                return None
            return self._reading(self._usage(program, env), asked_at)
        except _Fault as fault:
            return AgentLimits(
                self.limits_profile,
                absence=LimitsAbsence.UNREADABLE,
                stale_source=_STAMP,
                note=LimitsNote.SIGN_IN if fault.sign_in else None,
            )
        except Exception:  # noqa: BLE001 -- a reader never takes a screen down
            return AgentLimits(
                self.limits_profile, absence=LimitsAbsence.UNREADABLE, stale_source=_STAMP
            )

    def _is_grok(self, program: str, env: dict[str, str]) -> bool:
        try:
            code, out, _ = self._run((program, "--version"), _VERSION_SECONDS, env)
        except Exception:  # noqa: BLE001 -- a program that cannot say what it is, is not Grok
            return False
        lines = out.decode("utf-8", "replace").splitlines()
        return code == 0 and bool(lines) and bool(_GROK_VERSION.match(lines[0].strip()))

    def _usage(self, program: str, env: dict[str, str]) -> bytes:
        try:
            code, out, err = self._run((program, "usage", "--json"), _USAGE_SECONDS, env)
        except Exception:  # noqa: BLE001 -- a timeout, a vanished file: unreadable
            raise _Fault from None
        if code != 0:
            raise _Fault(sign_in=_SIGNED_OUT in err[:_MAX_OUTPUT_BYTES])
        if len(out) > _MAX_OUTPUT_BYTES:
            raise _Fault
        return out

    def _reading(self, out: bytes, asked_at: datetime) -> AgentLimits:
        document = _loads(out)
        if not isinstance(document, dict) or document.get("status") != "ok":
            raise _Fault
        if document.get("partialFailure") is not None:
            raise _Fault
        period = document.get("period")
        label = _PERIODS.get(period) if isinstance(period, str) else None
        used = document.get("usedPercent")
        if label is None or isinstance(used, bool) or not isinstance(used, int | float):
            raise _Fault
        if not 0 <= used <= 100:
            raise _Fault
        resets = document.get("resetsAt")
        # A reset that cannot be read keeps the figure without a countdown, as Cursor's does.
        window = _window(label, used, _instant(resets), now=self._now)
        if window is None:
            return AgentLimits(
                self.limits_profile, absence=LimitsAbsence.NO_READING, stale_source=_STAMP
            )
        return AgentLimits(
            self.limits_profile, (window,), observed_at=asked_at, stale_source=_STAMP, live=True
        )
