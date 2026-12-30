#!/usr/bin/env python3
"""Qualify built Grok plugins by installing them into a throwaway home and reading Grok's lists.

No model runs. Each plugin is installed with `grok plugin install <dir> --trust` into a
scratch GROK_HOME, and `grok inspect --json`, run in a scratch git repo, says what loaded
(measured by scripts/probes/grok-probe.sh, grok 2.0.15). The cases:
  - install: each install exits 0 and names the plugin by the folder's name (Grok names a
    local install after its folder, so a build folder named otherwise installs under
    another name).
  - skill-discovery: the skills inspect lists from each plugin are exactly the skill
    folders its build emitted, plus its commands (inspect lists a command among the
    skills).
  - command-discovery: every command the build emitted is listed.
  - agent-discovery: the agents inspect lists from each plugin, as `<plugin>:<name>`, are
    exactly the agents/*.md its build emitted.
  - hooks: a build with hooks/hooks.json has that file listed from its install.
  - owner-home-untouched: the invoking user's Grok config.toml and installed-plugins/
    hash the same before and after. Only those two: the files an install writes. Trusted
    folders, sessions and the daemon's own files are not fingerprinted.

The first --plugin is the one under test; later ones come in the same way, by argument,
so this code names no other plugin or repo.

Usage:
  qualify.py --run --home H --workdir D --plugin DIR NAME [--plugin DIR NAME]...
             [--evidence E] [--bin BIN] [--owner-home O]

--run refuses the invoking user's own HOME (or --owner-home); scripts/host-install-check.py
--isolated is the caller that makes H a scratch dir. Every grok call gets HOME=H,
GROK_HOME=H/.grok, TERM=dumb and, from the caller's environment, only PATH, the locale and
TMPDIR: Grok also reads other agents' folders under HOME, so the scratch HOME keeps the
owner's out.
No login is copied: nothing here needs one. The owner's Grok home is $GROK_HOME, else
~/.grok, of the invoking environment. --evidence writes E/results.json and E/inspect.json,
and refuses a dir inside this repo or the git checkout holding a plugin: they carry
scratch paths. Exit 0 when every case passed, 1 when one failed, 2 on an input this harness
cannot judge.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SCHEMA = "grok-qualify.v1"
TIMEOUT = 300
CASES = [
    ("install", "each plugin installs with `grok plugin install <dir> --trust`, named after its folder"),
    ("skill-discovery", "the skills inspect lists from each plugin are exactly its emitted "
     "skill folders and commands"),
    ("command-discovery", "every command each build emitted is listed"),
    ("agent-discovery", "the agents inspect lists from each plugin are exactly its emitted agents"),
    ("hooks", "a build's hooks/hooks.json is listed from its install"),
    ("owner-home-untouched", "the invoking user's Grok config.toml and installed-plugins/ hash "
     "the same before and after"),
]
INSTALLED = re.compile(r"^Installed 1 plugin\(s\) from .*: (\S+)\s*$", re.M)


class Unjudgeable(Exception):
    pass


def checkout_root(path):
    """The git checkout that holds path, else path itself: evidence must stay out of it."""
    r = subprocess.run(["git", "-C", str(path), "rev-parse", "--show-toplevel"],
                       capture_output=True, text=True)
    top = r.stdout.strip()
    return Path(top).resolve() if r.returncode == 0 and top else Path(path).resolve()


def session_pids(sid):
    """Every live process in session sid: field 6 of /proc/<pid>/stat, or, with no /proc
    (macOS), each pid `ps` lists whose getsid is sid, as clean-machine-run.sh does."""
    try:
        entries = os.listdir("/proc")
    except OSError:
        entries = []
    if "self" not in entries:
        out = subprocess.run(["ps", "-A", "-o", "pid=,stat="], capture_output=True, text=True,
                             check=True).stdout
        pids = []
        for line in out.splitlines():
            f = line.split()
            if len(f) < 2 or f[1].startswith("Z"):
                continue
            try:
                if os.getsid(int(f[0])) == sid:
                    pids.append(int(f[0]))
            except (OSError, ValueError):
                pass
        return pids
    pids = []
    for d in entries:
        if not d.isdigit():
            continue
        try:
            stat = open(f"/proc/{d}/stat").read()
        except OSError:
            continue
        fields = stat[stat.rindex(")") + 2:].split()
        if len(fields) > 3 and fields[3] == str(sid) and fields[0] != "Z":
            pids.append(int(d))
    return pids


def kill_session(sid):
    """Kill every process left in the grok call's session: Grok starts a background service
    that can outlive the call, with the scratch home as its own."""
    for _ in range(50):
        pids = session_pids(sid)
        for p in pids:
            try:
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass
        if not pids:
            return
        time.sleep(0.1)


def kill_grok_home(grok_home):
    """Kill every process of this user whose environment holds GROK_HOME=<grok_home>: Grok's
    background service takes the scratch home as its own and can leave the call's session
    (scripts/probes/grok-probe.sh finds it the same way). Read from /proc, so not on a
    machine without it."""
    want = f"GROK_HOME={grok_home}".encode()
    mine, p = set(), os.getpid()
    while p > 1:  # this process and its ancestors are never the host's
        mine.add(p)
        try:
            with open(f"/proc/{p}/stat") as fh:
                p = int(fh.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    for _ in range(50):
        pids = []
        try:
            entries = os.listdir("/proc")
        except OSError:
            return
        for d in entries:
            if not d.isdigit() or int(d) in mine:
                continue
            try:
                if os.stat(f"/proc/{d}").st_uid != os.getuid():
                    continue
                with open(f"/proc/{d}/environ", "rb") as fh:
                    if want in fh.read().split(b"\0"):
                        pids.append(int(d))
            except OSError:
                continue
        if not pids:
            return
        for p in pids:
            try:
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(0.1)


def wait_unreaped(proc, timeout):
    """Wait for the leader to exit but leave it unreaped where os.waitid allows: while it
    is a zombie its pid, the session id kill_session scans for, cannot be reused."""
    if not hasattr(os, "waitid"):
        proc.wait(timeout=timeout)
        return
    deadline = time.monotonic() + timeout
    while os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None:
        if time.monotonic() >= deadline:
            raise subprocess.TimeoutExpired(proc.args, timeout)
        time.sleep(0.05)


def run_host(cmd, cwd, env, timeout=TIMEOUT):
    """(exit code or "timeout", stdout) for one grok call, run as the leader of its own
    session and with that session killed afterwards, and every process left under the
    call's GROK_HOME too."""
    out = Path(env["HOME"]) / f".qualify-out-{os.getpid()}"
    with open(out, "w") as fh:
        proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=fh, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True)
        timed_out = False
        try:
            wait_unreaped(proc, timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            kill_session(proc.pid)
            rc = proc.wait()
            kill_grok_home(env["GROK_HOME"])
    text = out.read_text(errors="replace")
    out.unlink()
    return ("timeout" if timed_out else rc), text


def tree_hashes(root):
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        for f in filenames:
            p = Path(dirpath) / f
            if p.is_file():
                out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def owner_grok_home(owner):
    env_home = os.environ.get("GROK_HOME")
    return Path(env_home) if env_home else owner / ".grok"


def owner_fingerprint(grok_home):
    h = hashlib.sha256()
    for top in (grok_home / "config.toml", grok_home / "installed-plugins"):
        if top.is_file():
            h.update(f"{top}\0{hashlib.sha256(top.read_bytes()).hexdigest()}\n".encode())
        elif top.is_dir():
            for rel, digest in sorted(tree_hashes(top).items()):
                h.update(f"{top}/{rel}\0{digest}\n".encode())
    return h.hexdigest()


def emitted(out):
    """(skill folders, commands, agents) the build emitted."""
    sk = sorted(p.name for p in (out / "skills").iterdir()
                if (p / "SKILL.md").is_file()) if (out / "skills").is_dir() else []
    cmds = sorted(p.stem for p in (out / "commands").glob("*.md")) \
        if (out / "commands").is_dir() else []
    agents = []
    for p in sorted((out / "agents").glob("*.md")) if (out / "agents").is_dir() else []:
        if p.name == "README.md":
            continue
        m = re.search(r"^name:\s*['\"]?([A-Za-z0-9._-]+)", p.read_text(errors="replace"), re.M)
        agents.append(m.group(1) if m else p.stem)
    return sk, cmds, agents


class Run:
    def __init__(self, args, plugins):
        self.args, self.plugins = args, plugins
        self.home = Path(args.home).resolve()
        self.grok_home = self.home / ".grok"
        self.work = Path(args.workdir).resolve()
        self.cases, self.inspect = [], None
        keep = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "TMPDIR") if k in os.environ}
        self.env = {**keep, "HOME": str(self.home), "GROK_HOME": str(self.grok_home),
                    "TERM": "dumb"}

    def record(self, case, ok, detail=""):
        self.cases.append({"case": case, "status": "passed" if ok else "failed",
                           "detail": detail})
        print(f"{'ok  ' if ok else 'FAIL'} {case}" + (f": {detail}" if detail else ""))

    def run(self, owner_grok):
        before = owner_fingerprint(owner_grok)
        self.grok_home.mkdir(parents=True, exist_ok=True)
        repo = self.work / "inspect"
        repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "--template=", str(repo)], env=self.env,
                       check=True, capture_output=True)
        self.install(repo)
        self.lists(repo)
        after = owner_fingerprint(owner_grok)
        self.record("owner-home-untouched", before == after,
                    "" if before == after else "the invoking user's Grok config.toml or "
                    "installed-plugins changed")
        status = "passed" if all(c["status"] == "passed" for c in self.cases) else "failed"
        return {"schema": SCHEMA, "status": status, "cases": self.cases,
                "plugins": [{"dir": str(d), "name": n} for d, n in self.plugins]}

    def install(self, repo):
        problems = []
        for src, name in self.plugins:
            rc, out = run_host([self.args.bin, "plugin", "install", str(src), "--trust"],
                               repo, self.env)
            got = INSTALLED.findall(out)
            if rc != 0:
                problems.append(f"{name}: grok plugin install exit {rc} "
                                f"({(out.strip().splitlines() or ['no output'])[-1]})")
            elif got[-1:] != [name]:
                problems.append(f"{name}: the install named {got[-1] if got else 'nothing'}")
        self.record("install", not problems, "; ".join(problems))

    def lists(self, repo):
        rc, out = run_host([self.args.bin, "inspect", "--json"], repo, self.env)
        try:
            d = json.loads(out) if rc == 0 else None
        except ValueError:
            d = None
        if not isinstance(d, dict):
            why = f"grok inspect --json gave no JSON (exit {rc})"
            for case in ("skill-discovery", "command-discovery", "agent-discovery", "hooks"):
                self.record(case, False, why)
            return
        self.inspect = d

        def ours(e, name):
            return isinstance(e, dict) and (e.get("source") or {}).get("plugin_name") == name

        sk_why, cmd_why, ag_why, hk_why = [], [], [], []
        any_sk = any_ag = False
        for src, name in self.plugins:
            want_sk, want_cmd, want_ag = emitted(src)
            any_sk, any_ag = any_sk or bool(want_sk), any_ag or bool(want_ag)
            listed = {e.get("name") for e in d.get("skills") or [] if ours(e, name)}
            missing = sorted(set(want_sk) - listed)
            extra = sorted(listed - set(want_sk) - set(want_cmd))
            if missing:
                sk_why.append(f"{name}: emitted, not listed: " + ", ".join(missing))
            if extra:
                sk_why.append(f"{name}: listed, not emitted: " + ", ".join(extra))
            gone = sorted(set(want_cmd) - listed)
            if gone:
                cmd_why.append(f"{name}: emitted, not listed: " + ", ".join(gone))
            agents = {e.get("name") for e in d.get("agents") or [] if ours(e, name)}
            want = {f"{name}:{a}" for a in want_ag}
            if want - agents:
                ag_why.append(f"{name}: emitted, not listed: " + ", ".join(sorted(want - agents)))
            if agents - want:
                ag_why.append(f"{name}: listed, not emitted: " + ", ".join(sorted(agents - want)))
            if (src / "hooks" / "hooks.json").is_file():
                hooks = [h for h in d.get("hooks") or [] if ours(h, name)]
                if not any(str(h.get("target") or "").endswith("/hooks/hooks.json") for h in hooks):
                    hk_why.append(f"{name}: hooks/hooks.json is not listed")
        if not any_sk:
            sk_why.append("the builds emitted no skill: nothing to compare")
        if not any_ag:
            ag_why.append("the builds emitted no agent: nothing to compare")
        self.record("skill-discovery", not sk_why, "; ".join(sk_why))
        self.record("command-discovery", not cmd_why, "; ".join(cmd_why))
        self.record("agent-discovery", not ag_why, "; ".join(ag_why))
        self.record("hooks", not hk_why, "; ".join(hk_why))


def parse(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--run", action="store_true", required=True)
    ap.add_argument("--home", required=True)
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--plugin", nargs=2, action="append", metavar=("DIR", "NAME"), required=True)
    ap.add_argument("--evidence", metavar="DIR")
    ap.add_argument("--bin", default="grok")
    ap.add_argument("--owner-home")
    return ap.parse_args(argv)


def main(argv=None):
    args = parse(argv)
    try:
        owner = Path(args.owner_home or Path.home()).resolve()
        home = Path(args.home).resolve()
        if home == owner:
            raise Unjudgeable(f"--home {home} is the invoking user's own HOME")
        if shutil.which(args.bin) is None and not os.access(args.bin, os.X_OK):
            raise Unjudgeable(f"{args.bin} is not on PATH")
        args.bin = shutil.which(args.bin) or str(Path(args.bin).absolute())
        plugins = []
        for d, name in args.plugin:
            p = Path(d).resolve()
            if not (p / ".grok-plugin" / "plugin.json").is_file() or not (p / "skills").is_dir():
                raise Unjudgeable(f"{p} is not a built Grok plugin (no .grok-plugin/plugin.json or skills/)")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
                raise Unjudgeable(f"plugin name {name!r} is not a plugin name")
            if p.name != name:
                raise Unjudgeable(f"{p} would install as {p.name!r}, not {name!r}: Grok names a "
                                  "local install after its folder")
            plugins.append((p, name))
        if args.evidence:
            ev = Path(args.evidence).resolve()
            for root in [REPO] + [checkout_root(p) for p, _ in plugins]:
                if ev == root or root in ev.parents:
                    raise Unjudgeable(f"--evidence {ev} is inside {root}; the lists carry scratch paths")
        run = Run(args, plugins)
        evidence = run.run(owner_grok_home(owner))
    except Unjudgeable as e:
        print(f"qualify: {e}", file=sys.stderr)
        return 2
    if args.evidence:
        out = Path(args.evidence)
        out.mkdir(parents=True, exist_ok=True)
        (out / "results.json").write_text(json.dumps(evidence, indent=2) + "\n")
        if run.inspect is not None:
            (out / "inspect.json").write_text(json.dumps(run.inspect, indent=2) + "\n")
    print(f"qualify: {evidence['status']} — "
          f"{sum(c['status'] == 'passed' for c in evidence['cases'])} passed, "
          f"{sum(c['status'] == 'failed' for c in evidence['cases'])} failed")
    return 0 if evidence["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
