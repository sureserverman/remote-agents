#!/usr/bin/env python3
"""Qualify built OpenCode plugins by installing them into a throwaway HOME and asking OpenCode what loaded.

OpenCode 2 has no plugin manifest. The recorded install shape (hosts/opencode/host.yaml
install_shape) is what this harness writes into the scratch HOME's opencode.json:
  - a package (a dir with package.json) is copied to
    <home>/.local/share/opencode-plugins/<name> and named by that directory in `plugins`;
    its setup registers its skills, agents and commands;
  - a plugin dir without package.json (skills/ only) is copied the same way and its
    skills/ goes into `skills.paths`. Its commands and permission entries are that
    plugin's own installer's to write, so they are not installed or compared here.

Every host call runs with --standalone or as a private `opencode serve` on a free port of
its own, so none reaches for the background service's managed port.

Cases, in order:
  - the listings need no login and no model. A private server, password-protected, answers
    OpenCode's own lists. It runs twice: first with no plugin configured, for OpenCode's
    built-in agents and commands, then with the install. Every skill each build emitted
    must be listed from its copy (the skill's `path`), and no other skill from a copy; the
    agents and commands the install added to the built-in lists must be exactly the ones
    the packages emitted. A set difference is printed and fails, and so does a build side
    with nothing to compare.
  - the backlog: `opencode run --standalone -m <model>` in a repo whose docs/backlog.md
    holds a `## BL-<three digits> — probe entry` heading (PROBE_ID) asks the backlog skill
    for the open entries. The scratch store must then hold a completed `skill` tool part
    loading `backlog`, and the session's text must name that id. `opencode run` can refuse
    a tool call and still exit 0, so the store decides, not the exit.

The first --plugin is the one under test; later ones come in the same way, by argument,
so this code names no other plugin or repo.

Usage:
  qualify.py --run --home H --workdir D --plugin DIR NAME [--plugin DIR NAME]... --model ID
             [--credentials STORE] [--evidence E] [--bin BIN] [--owner-home O]

--run refuses the invoking user's own HOME (or --owner-home); scripts/host-install-check.py
--isolated is the caller that makes H a scratch dir. Every opencode call gets HOME=H and,
from the caller's environment, only PATH, the locale and TMPDIR. --credentials is the
OpenCode store that holds the login (default: the invoking user's
~/.local/share/opencode/opencode.db), opened read-only. Only the rows of its `credential`
table whose integration is the --model's provider (the part before the first `/`) are
copied, into H's own store once OpenCode has created it, and H's store is removed when
the run ends (a SIGKILL leaves it). The invoking user's ~/.config/opencode (opencode.json,
opencode.jsonc, config.json, skills, commands, agents, plugins) is hashed before and
after, and a change fails the run. --evidence writes E/results.json and the backlog
transcript (the session's tool and text parts, read from H's store), and refuses a dir
inside this repo or the git checkout holding a plugin. Exit 0 when every case passed, 1
when one failed, 2 on an input this harness cannot judge.
"""
import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SCHEMA = "opencode-qualify.v2"
TIMEOUT = 600
LIST_WAIT = 30
OWNER_FILES = ("opencode.json", "opencode.jsonc", "config.json", "skills", "commands", "agents",
               "plugins")
CASES = [
    ("install", "each plugin is copied byte for byte to <home>/.local/share/opencode-plugins/<name>"),
    ("skill-discovery", "OpenCode's skill list holds, from the copies, exactly the skills "
     "each build emitted"),
    ("agent-discovery", "the agents the install added to OpenCode's list are exactly the "
     "ones each package emitted"),
    ("command-discovery", "the commands the install added to OpenCode's list are exactly "
     "the ones each package emitted"),
    ("backlog-skill", "the backlog skill, run by name, loads through the skill tool and "
     "answers the probe id"),
    ("owner-home-untouched", "the invoking user's ~/.config/opencode hashes the same before "
     "and after"),
]
# The backlog probe's entry id: `BL-` and three digits, the form the backlog skill reads.
# Joined at run time so the source carries no register id of its own.
PROBE_ID = "BL-" + "417"
BACKLOG_PROMPT = ("Use the backlog skill to list the open entries in this repository's "
                  "backlog. Reply with the entry ids only.")
STORE = Path(".local") / "share" / "opencode" / "opencode.db"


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
    """Kill every process left in the host call's session: the host starts workers (a
    worker server, language servers) that outlive the call, with the scratch HOME as
    theirs. Like clean-machine-run.sh's kill_session; a child that starts a session of
    its own escapes it."""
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


def run_host(cmd, cwd, env, timeout, stdout):
    """(exit code or "timeout") for one host call, run as the leader of its own session
    and with that session killed afterwards."""
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=stdout, stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL, start_new_session=True)
    timed_out = False
    try:
        wait_unreaped(proc, timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        kill_session(proc.pid)
        rc = proc.wait()
    return "timeout" if timed_out else rc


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


def tree_hashes(root):
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in ("__pycache__", "node_modules"))
        for f in filenames:
            p = Path(dirpath) / f
            out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def owner_fingerprint(home):
    h = hashlib.sha256()
    base = home / ".config" / "opencode"
    for name in OWNER_FILES:
        top = base / name
        if top.is_file():
            h.update(f"{top}\0{hashlib.sha256(top.read_bytes()).hexdigest()}\n".encode())
        elif top.is_dir():
            for rel, digest in sorted(tree_hashes(top).items()):
                h.update(f"{top}/{rel}\0{digest}\n".encode())
    return h.hexdigest()



def is_package(d):
    """True for a package (a dir with package.json whose `.` export exists), False for a
    skills-only plugin dir."""
    pj = d / "package.json"
    if not pj.is_file():
        return False
    try:
        doc = json.loads(pj.read_text())
    except ValueError:
        raise Unjudgeable(f"{pj} is not JSON")
    exports = doc.get("exports") if isinstance(doc, dict) else None
    entry = exports.get(".") if isinstance(exports, dict) else exports
    if not isinstance(entry, str) or not (d / entry).is_file():
        raise Unjudgeable(f"{pj} exports no `.` entry that exists")
    return True


def ro(db):
    return sqlite3.connect("file:" + urllib.parse.quote(os.path.abspath(db)) + "?mode=ro", uri=True)


def login_rows(store, provider):
    """The `credential` rows of an OpenCode store for one provider, as dicts."""
    try:
        con = ro(store)
        try:
            cols = [r[1] for r in con.execute("pragma table_info(credential)")]
            if "integration_id" not in cols:
                raise Unjudgeable(f"{store} has no credential table: not an OpenCode 2 store")
            rows = con.execute("select * from credential where integration_id = ?",
                               (provider,)).fetchall()
        finally:
            con.close()
    except sqlite3.Error as e:
        raise Unjudgeable(f"{store} cannot be read as an OpenCode store ({e})")
    return [dict(zip(cols, r)) for r in rows]


def carry_login(store, rows):
    """Write the login rows into a scratch store OpenCode has created; return the count."""
    con = sqlite3.connect(store)
    try:
        cols = {r[1] for r in con.execute("pragma table_info(credential)")}
        for row in rows:
            keep = [c for c in row if c in cols]
            con.execute(f"insert or replace into credential ({', '.join(keep)}) "
                        f"values ({', '.join('?' * len(keep))})", [row[c] for c in keep])
        con.commit()
    finally:
        con.close()
    return len(rows)


def store_parts(store, directory):
    """The tool and text parts of every session in a store whose directory is directory,
    oldest first, as dicts; [] when the store or its tables are missing."""
    if not Path(store).is_file():
        return []
    try:
        con = ro(store)
        try:
            rows = con.execute(
                "select p.data from session_part p join session_v2 s on s.id = p.session_id "
                "where s.directory = ? order by p.time_created, p.message_id, p.ordinal",
                (str(directory),)).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []
    out = []
    for (data,) in rows:
        try:
            part = json.loads(data)
        except (TypeError, ValueError):
            continue
        if isinstance(part, dict):
            out.append(part)
    return out


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def ids(items):
    return {x.get("id") or x.get("name") for x in items if isinstance(x, dict)}


def stems(d, pattern="*.md"):
    return sorted(p.stem for p in d.glob(pattern)) if d.is_dir() else []


def emitted_skills(out):
    d = out / "skills"
    return sorted(p.name for p in d.iterdir() if (p / "SKILL.md").is_file()) if d.is_dir() else []


def init_repo(path, env):
    path.mkdir(parents=True)
    for cmd in (["git", "init", "-q", "--template="], ["git", "config", "user.name", "Qualify"],
                ["git", "config", "user.email", "qualify@example.com"]):
        subprocess.run(cmd, cwd=path, env=env, check=True, capture_output=True)



class Run:
    def __init__(self, args, plugins, rows):
        self.args, self.plugins, self.rows = args, plugins, rows
        self.home = Path(args.home).resolve()
        self.work = Path(args.workdir).resolve()
        self.root = self.home / ".local" / "share" / "opencode-plugins"
        self.store = self.home / STORE
        self.cfg = self.home / ".config" / "opencode" / "opencode.json"
        self.conf = None
        self.cases, self.transcripts = [], {}
        keep = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "TMPDIR") if k in os.environ}
        self.env = {**keep, "HOME": str(self.home), "TERM": "dumb"}

    def record(self, case, ok, detail=""):
        self.cases.append({"case": case, "status": "passed" if ok else "failed",
                           "detail": detail})
        print(f"{'ok  ' if ok else 'FAIL'} {case}" + (f": {detail}" if detail else ""))

    def opencode(self, cwd, *args, timeout=TIMEOUT):
        """(stdout, exit). stdout goes to a file, not a pipe: a large listing piped to a
        reader came back cut short."""
        out = self.work / f".out-{os.getpid()}"
        with open(out, "w") as fh:
            rc = run_host([self.args.bin, *args], cwd, self.env, timeout, fh)
        text = out.read_text(errors="replace")
        out.unlink()
        return text, rc

    def run(self, owner_home):
        before = owner_fingerprint(owner_home)
        # The HOME will hold the login: nobody else may read it.
        self.home.mkdir(parents=True, exist_ok=True)
        os.chmod(self.home, 0o700)
        self.work.mkdir(parents=True, exist_ok=True)
        try:
            self.install()
            self.listings()
            self.backlog()
        finally:
            # The login lives in the scratch store only while the host runs: a kept or
            # reused scratch HOME never holds it afterwards.
            for suffix in ("", "-wal", "-shm", "-journal"):
                Path(str(self.store) + suffix).unlink(missing_ok=True)
        after = owner_fingerprint(owner_home)
        self.record("owner-home-untouched", before == after,
                    "" if before == after else "the invoking user's OpenCode config changed")
        status = "passed" if all(c["status"] == "passed" for c in self.cases) else "failed"
        return {"schema": SCHEMA, "status": status, "cases": self.cases,
                "plugins": [{"dir": str(d), "name": n} for d, n, _ in self.plugins]}

    def write_config(self, conf):
        self.cfg.parent.mkdir(parents=True, exist_ok=True)
        self.cfg.write_text(json.dumps(conf, indent=2) + "\n")

    def install(self):
        problems = []
        conf = {"$schema": "https://opencode.ai/config.json", "plugins": [], "skills": {"paths": []}}
        for src, name, package in self.plugins:
            dest = self.root / name
            if dest.exists():
                problems.append(f"{name}: {dest} already exists")
                continue
            shutil.copytree(src, dest, ignore=shutil.ignore_patterns("__pycache__", "node_modules"))
            if tree_hashes(dest) != tree_hashes(src):
                problems.append(f"{name}: the copy differs from the build")
            if package:
                conf["plugins"].append(str(dest))
            else:
                conf["skills"]["paths"].append(str(dest / "skills"))
        self.conf = conf
        self.write_config(conf)
        self.record("install", not problems, "; ".join(problems))

    def lists(self, cwd, done):
        """OpenCode's skill, agent and command lists from a private server in cwd, read
        until done(lists) holds and two reads a second apart agree, or LIST_WAIT runs out
        (the server's start has a LIST_WAIT of its own); a failed read is retried. None
        when the server never answered."""
        port, password = free_port(), base64.b16encode(os.urandom(24)).decode()
        auth = "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode()
        loc = urllib.parse.quote(str(cwd), safe="")
        log = open(self.work / f"serve-{port}.log", "w")
        proc = subprocess.Popen([self.args.bin, "serve", "--hostname", "127.0.0.1", "--port", str(port)],
                                cwd=cwd, env={**self.env, "OPENCODE_SERVER_PASSWORD": password},
                                stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                start_new_session=True)

        def get(kind):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/{kind}?location%5Bdirectory%5D={loc}",
                headers={"Authorization": auth})
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.load(r)

        try:
            deadline = time.time() + LIST_WAIT
            while True:
                try:
                    get("info")
                    break
                except (urllib.error.URLError, OSError, ValueError):
                    if proc.poll() is not None or time.time() > deadline:
                        return None
                    time.sleep(0.5)
            last, deadline = None, time.time() + LIST_WAIT
            while True:
                try:
                    got = {k: get(k).get("data") or [] for k in ("skill", "agent", "command")}
                except (urllib.error.URLError, OSError, ValueError):
                    if proc.poll() is not None or time.time() > deadline:
                        return last
                    time.sleep(1)
                    continue
                if (got == last and done(got)) or time.time() > deadline:
                    return got
                last = got
                time.sleep(1)
        finally:
            kill_session(proc.pid)
            proc.wait()
            log.close()

    def listings(self):
        repo = self.work / "listing"
        init_repo(repo, self.env)
        # OpenCode's own agents and commands, with no plugin configured.
        self.write_config({"$schema": "https://opencode.ai/config.json"})
        base = self.lists(repo, lambda got: bool(got["agent"]))
        self.write_config(self.conf)
        packages = [d for d, _, package in self.plugins if package]
        want = {
            "skill": {(n, s) for d, n, _ in self.plugins for s in emitted_skills(d)},
            "agent": {a for d in packages for a in stems(d / "agents")},
            "command": {c for d in packages for c in stems(d / "commands")},
        }
        prefix = str(self.root) + os.sep

        def from_copies(skills):
            listed = set()
            for s in skills:
                loc = os.path.normpath(s.get("path") or "") if isinstance(s, dict) else ""
                parts = loc[len(prefix):].split(os.sep) if loc.startswith(prefix) else []
                if len(parts) == 4 and parts[1] == "skills" and parts[3] == "SKILL.md":
                    listed.add((parts[0], parts[2]))
            return listed

        got = self.lists(repo, lambda g: want["skill"] <= from_copies(g["skill"])
                         and want["agent"] <= ids(g["agent"]) and want["command"] <= ids(g["command"]))
        if base is None or got is None:
            why = "the private server never answered" + (" (baseline)" if base is None else "")
            for case in ("skill-discovery", "agent-discovery", "command-discovery"):
                self.record(case, False, why)
            return
        self.diff("skill-discovery", want["skill"], from_copies(got["skill"]), lambda x: f"{x[0]}/{x[1]}")
        for kind in ("agent", "command"):
            self.diff(f"{kind}-discovery", want[kind], ids(got[kind]) - ids(base[kind]), str)

    def diff(self, case, want, have, show):
        missing, extra = sorted(want - have), sorted(have - want)
        self.record(case, bool(want) and not missing and not extra, "; ".join(x for x in (
            not want and "the builds emitted none: nothing to compare",
            missing and "emitted, not listed: " + ", ".join(map(show, missing)),
            extra and "listed, not emitted: " + ", ".join(map(show, extra))) if x))

    def backlog(self):
        repo = self.work / "backlog"
        init_repo(repo, self.env)
        (repo / "docs").mkdir()
        (repo / "docs" / "backlog.md").write_text(
            f"# Backlog\n\n## {PROBE_ID} — probe entry\n\n- **Added:** 2026-01-01\n"
            "- **What:** a probe entry.\n")
        for cmd in (["git", "add", "-A"], ["git", "-c", "core.hooksPath=/dev/null", "commit", "-q",
                                           "-m", "qualify: seed"]):
            subprocess.run(cmd, cwd=repo, env=self.env, check=True, capture_output=True)
        # The listing server created the scratch store; a run with none would start bare.
        if not self.store.is_file():
            self.opencode(repo, "session", "list", "--standalone", timeout=60)
        if not self.store.is_file():
            self.record("backlog-skill", False, "OpenCode created no store in the scratch HOME")
            return
        os.chmod(self.store, 0o600)
        carry_login(self.store, self.rows)
        text, rc = self.opencode(repo, "run", "--standalone", "-m", self.args.model, BACKLOG_PROMPT)
        parts = store_parts(self.store, repo)
        self.transcripts["backlog"] = "".join(json.dumps(p) + "\n" for p in parts)
        loaded, answer = False, []
        for part in parts:
            state = part.get("state") if isinstance(part.get("state"), dict) else {}
            if part.get("type") == "tool" and part.get("name") == "skill" \
                    and (state.get("input") or {}).get("id") == "backlog" \
                    and state.get("status") == "completed":
                loaded = True
            elif part.get("type") == "text" and isinstance(part.get("text"), str):
                answer.append(part["text"])
        why = [w for w, bad in ((f"exit {rc}", rc != 0),
                                ("the skill tool never loaded backlog", not loaded),
                                (f"the answer does not name {PROBE_ID}", PROBE_ID not in "".join(answer)))
               if bad]
        self.record("backlog-skill", not why, "; ".join(why))


def parse(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--run", action="store_true", required=True)
    ap.add_argument("--home", required=True)
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--plugin", nargs=2, action="append", metavar=("DIR", "NAME"), required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--credentials")
    ap.add_argument("--evidence", metavar="DIR")
    ap.add_argument("--bin", default="opencode")
    ap.add_argument("--owner-home")
    return ap.parse_args(argv)


def main(argv=None):
    args = parse(argv)
    try:
        owner = Path(args.owner_home or Path.home()).resolve()
        home = Path(args.home).resolve()
        if home == owner:
            raise Unjudgeable(f"--home {home} is the invoking user's own HOME")
        args.credentials = args.credentials or str(owner / STORE)
        if not os.path.isfile(args.credentials):
            raise Unjudgeable("the OpenCode store holding the login is not a file (give --credentials)")
        provider = args.model.split("/", 1)[0]
        if "/" not in args.model or not provider:
            raise Unjudgeable(f"--model {args.model!r} is not <provider>/<model>")
        rows = login_rows(args.credentials, provider)
        if not rows:
            raise Unjudgeable(f"the store holds no login for provider {provider}")
        if shutil.which(args.bin) is None and not os.access(args.bin, os.X_OK):
            raise Unjudgeable(f"{args.bin} is not on PATH")
        args.bin = shutil.which(args.bin) or str(Path(args.bin).absolute())
        plugins = []
        for d, name in args.plugin:
            p = Path(d).resolve()
            if not p.is_dir() or not (p / "skills").is_dir():
                raise Unjudgeable(f"{p} is not a built OpenCode plugin (no skills/)")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
                raise Unjudgeable(f"plugin name {name!r} is not a directory name")
            plugins.append((p, name, is_package(p)))
        if args.evidence:
            ev = Path(args.evidence).resolve()
            for root in [REPO] + [checkout_root(p) for p, _, _ in plugins]:
                if ev == root or root in ev.parents:
                    raise Unjudgeable(f"--evidence {ev} is inside {root}; transcripts carry scratch paths")
        run = Run(args, plugins, rows)
        evidence = run.run(owner)
    except Unjudgeable as e:
        print(f"qualify: {e}", file=sys.stderr)
        return 2
    if args.evidence:
        out = Path(args.evidence)
        out.mkdir(parents=True, exist_ok=True)
        (out / "results.json").write_text(json.dumps(evidence, indent=2) + "\n")
        for name, text in run.transcripts.items():
            (out / f"transcript-{name}.jsonl").write_text(text)
    print(f"qualify: {evidence['status']} — "
          f"{sum(c['status'] == 'passed' for c in evidence['cases'])} passed, "
          f"{sum(c['status'] == 'failed' for c in evidence['cases'])} failed")
    return 0 if evidence["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
