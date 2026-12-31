#!/usr/bin/env python3
"""Model-free joint lifecycle probe for the Antigravity and Pi hosts in one profile.

    python3 scripts/probes/host-coexistence.py [--json] [--keep]
        [--bin-agy PATH] [--bin-pi PATH]

One isolated HOME and one scratch git project exercise both installed builds together:
  - seed a same-name foreign skill, unrelated preferences and both packages; verify
    collision reporting (Antigravity lists both skill owners, Pi's first package wins
    and its interactive startup shows the skipped loser);
  - start clean, install both planning packages from copied packaged bytes, compare
    the installed trees, and check preference bytes stay preserved;
  - change a two-task plan through 0/2, 1/2 and 2/2 and run each installed tree's real
    status/renderer command;
  - upgrade both packages and reload, check a survivor after removing in both orders,
    and check no stale extension commands/callbacks remain;
  - simulate a missing CLI and a broken profile, then remove the isolated environment
    and stop any tmux session the probe created.

No model, network call or live profile edit is made. Exit 0 only when every case and
cleanup passes, 1 on a failed case, 2 on a usage error.
"""
import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve()
REPO = next(d for d in HERE.parents if (d / "build" / "build.py").is_file())
FIXTURES = REPO / "scripts" / "tests" / "fixtures" / "host-coexistence"
AGY_SRC = REPO / "plugins" / "antigravity" / "planning"
PI_SRC = REPO / "packages" / "pi"
SKILLS = (
    "applying-design-handoff", "architecting-projects", "backlog", "brainstorming",
    "decisions", "executing-plans", "honest-gates", "migrating-plans",
    "planning-projects", "project-maturity", "workflow-spec",
)
EXTENSION_COMMANDS = ("planning-diagnose", "plan-view", "backlog", "decisions",
                      "project-maturity")
SKILL_PREFIX = "skill" + ":"
TMUX_PREFIX = "host-coexist-"
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
ACTIVE_SESSIONS = []


class ProbeError(Exception):
    """A measured refusal or failed case."""


# ---- exported validators used by the probe and its negative tests ----

def detect_duplicate_skills(entries):
    """{skill: sorted owners} for skills listed by more than one plugin entry."""
    owners = {}
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        for skill in entry.get("skills") or []:
            if isinstance(skill, str):
                owners.setdefault(skill, []).append(name)
    return {skill: sorted(names) for skill, names in owners.items() if len(names) > 1}


def check_progress(kind, output, expected_done, expected_total):
    """Problems comparing a host's real progress output with expected counts."""
    problems = []
    if not isinstance(output, str) or not output.strip():
        return ["empty progress output from the installed tree"]
    if kind == "json":
        try:
            doc = json.loads(output)
        except ValueError as e:
            return [f"renderer JSON is invalid: {e}"]
        groups = doc.get("groups") if isinstance(doc, dict) else None
        if not isinstance(groups, list) or not groups:
            return ["renderer JSON has no plan groups"]
        g = groups[0]
        if g.get("done") != expected_done or g.get("total") != expected_total:
            problems.append(
                f"renderer reports {g.get('done')}/{g.get('total')}, expected "
                f"{expected_done}/{expected_total}")
    elif kind == "agy-statusline":
        text = ANSI_RE.sub("", output).strip()
        m = re.search(r"\b(\d+)/(\d+)\b", text)
        if not m:
            problems.append("statusline output has no done/total count")
        elif int(m.group(1)) != expected_done or int(m.group(2)) != expected_total:
            problems.append(
                f"statusline reports {m.group(1)}/{m.group(2)}, expected "
                f"{expected_done}/{expected_total}")
    else:
        problems.append(f"unknown progress output kind: {kind}")
    return problems


def _under(path, roots):
    p = str(Path(path).resolve(strict=False))
    for root in roots:
        r = str(Path(root).resolve(strict=False))
        if p == r or p.startswith(r + os.sep):
            return True
    return False


def check_command_registration(commands, allowed_roots, expect_planning=True):
    """Problems with a Pi get_commands list for installed / reloaded / removed state."""
    problems = []
    entries = [c for c in (commands or []) if isinstance(c, dict)]
    names = [c.get("name") for c in entries if isinstance(c.get("name"), str)]
    relevant = [c for c in entries if isinstance(c.get("name"), str)
                and (c["name"].startswith(SKILL_PREFIX)
                     or c["name"] in EXTENSION_COMMANDS)]
    counts = {}
    for c in relevant:
        counts[c["name"]] = counts.get(c["name"], 0) + 1
    for name, n in sorted(counts.items()):
        if n > 1:
            problems.append(f"duplicate registration for {name} ({n})")
    for c in relevant:
        name = c["name"]
        info = c.get("sourceInfo") or {}
        path = info.get("path")
        if expect_planning:
            if name.startswith(SKILL_PREFIX):
                expected = SKILL_PREFIX + (name.split(":", 1)[1])
                if not any(name == SKILL_PREFIX + s for s in SKILLS):
                    continue
                expected = name
            elif name in EXTENSION_COMMANDS:
                expected = name
            else:
                continue
            if not isinstance(path, str) or not _under(path, allowed_roots):
                problems.append(f"{expected} is registered outside allowed install roots")
        else:
            if name in EXTENSION_COMMANDS or (
                    name.startswith(SKILL_PREFIX)
                    and name[len(SKILL_PREFIX):] in SKILLS):
                problems.append(f"{name} is still registered after removal")
    if expect_planning:
        for name in EXTENSION_COMMANDS:
            if name not in names:
                problems.append(f"missing extension command {name}")
        for skill in SKILLS:
            if SKILL_PREFIX + skill not in names:
                problems.append(f"missing skill command {SKILL_PREFIX}{skill}")
    return problems


def compare_preferences(before, after):
    """Problems where preserved preference bytes changed."""
    problems = []
    for key in sorted(set(before) | set(after)):
        if key not in before:
            problems.append(f"{key}: appeared during lifecycle")
        elif key not in after:
            problems.append(f"{key}: missing after lifecycle")
        elif before[key] != after[key]:
            problems.append(f"{key}: preference bytes changed")
    return problems


def validate_profile(home):
    """Problems for malformed host profile files before invoking host commands."""
    problems = []
    checks = [
        ("antigravity", Path(home) / ".gemini" / "antigravity-cli" / "settings.json"),
        ("pi", Path(home) / ".pi" / "agent" / "settings.json"),
        ("pi-trust", Path(home) / ".pi" / "agent" / "trust.json"),
    ]
    for label, path in checks:
        if not path.exists():
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            problems.append(f"{label}: unreadable profile {path.name}: {e}")
            continue
        if label in ("antigravity", "pi") and not isinstance(doc, dict):
            problems.append(f"{label}: profile {path.name} is not a JSON object")
    return problems


def check_cleanup(root, leftover_sessions):
    """Problems if the isolated root or a probe tmux session remains."""
    problems = []
    if Path(root).exists():
        problems.append(f"isolated root still exists: {Path(root).name}")
    for session in leftover_sessions or []:
        problems.append(f"tmux session still exists: {session}")
    return problems


# ---- process helpers ----

def tree_hashes(root):
    def fail(err):
        raise err
    out = {}
    for dirpath, dirnames, filenames in os.walk(root, onerror=fail):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        for name in sorted(filenames):
            p = Path(dirpath) / name
            if p.is_file() and p.suffix not in (".pyc", ".pyo"):
                out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def require_binary(path, label):
    if not path:
        raise ProbeError(f"missing CLI: {label} was not found on PATH")
    candidate = str(path)
    if os.sep in candidate:
        if not (os.path.isfile(candidate) and os.access(candidate, os.X_OK)):
            raise ProbeError(f"missing CLI: {label} is not executable: {candidate}")
    elif shutil.which(candidate) is None:
        raise ProbeError(f"missing CLI: {label} was not found on PATH")
    return candidate


def base_env(home):
    env = {}
    for k, v in os.environ.items():
        if k.startswith(("STAGED_PLANNING_", "PI_PLAN_", "ANTIGRAVITY_PLAN_",
                         "AGY_PLAN_", "PLANNING_SUPERVISOR")):
            continue
        if k in ("XDG_CONFIG_HOME", "PI_CODING_AGENT_DIR", "CODEX_HOME",
                 "CLAUDE_CONFIG_DIR"):
            continue
        env[k] = v
    tmp = Path(home) / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    env.update({
        "HOME": str(home),
        "TMPDIR": str(tmp),
        "TERM": "dumb",
        "PI_OFFLINE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "probe",
        "GIT_AUTHOR_EMAIL": "probe@example.invalid",
        "GIT_COMMITTER_NAME": "probe",
        "GIT_COMMITTER_EMAIL": "probe@example.invalid",
    })
    env.setdefault("PATH", "/usr/bin:/bin")
    return env


def run_proc(argv, cwd, env, timeout=120, input_text=None, what="command"):
    try:
        return subprocess.run([str(a) for a in argv], cwd=str(cwd), env=env,
                              input=input_text, capture_output=True, text=True,
                              timeout=timeout, stdin=None if input_text is not None
                              else subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise ProbeError(f"timeout after {timeout}s running {what}")
    except OSError as e:
        raise ProbeError(f"cannot run {what}: {e}")


def agy_run(bin_path, args, home, cwd, timeout=120):
    r = run_proc([bin_path, *args], cwd, base_env(home), timeout, what="agy")
    return r


def agy_plugins(bin_path, home, cwd):
    r = agy_run(bin_path, ["plugin", "list", "--json"], home, cwd, 60)
    if r.returncode != 0:
        raise ProbeError(f"agy plugin list --json exited {r.returncode}: {r.stderr[-200:]}")
    if not r.stdout.strip():
        raise ProbeError("agy plugin list --json printed nothing")
    try:
        doc = json.loads(r.stdout)
    except ValueError:
        raise ProbeError("agy plugin list --json did not print JSON")
    if not isinstance(doc, list):
        raise ProbeError("agy plugin list --json did not print a list")
    return doc


def pi_run(bin_path, args, home, cwd, timeout=120):
    return run_proc([bin_path, *args], cwd, base_env(home), timeout, what="pi")


def pi_settings(home):
    path = Path(home) / ".pi" / "agent" / "settings.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ProbeError(f"Pi settings unreadable: {e}")
    if not isinstance(doc, dict):
        raise ProbeError("Pi settings is not a JSON object")
    return doc


def pi_sources(home):
    agent = Path(home) / ".pi" / "agent"
    out = []
    for entry in pi_settings(home).get("packages") or []:
        src = entry if isinstance(entry, str) else entry.get("source")
        if not isinstance(src, str):
            continue
        p = Path(os.path.expanduser(src))
        if not p.is_absolute():
            p = agent / p
        out.append(p.resolve())
    return out


def pi_rpc(bin_path, home, project, commands, timeout=90):
    payload = "".join(json.dumps(c) + "\n" for c in commands)
    r = run_proc([bin_path, "--offline", "--no-mcp", "--mode", "rpc", "--no-session"],
                 project, base_env(home), timeout, input_text=payload, what="pi RPC")
    records = []
    for line in r.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except ValueError:
            continue
    return r, records


def pi_commands(bin_path, home, project):
    r, records = pi_rpc(bin_path, home, project,
                        [{"id": "c1", "type": "get_commands"}])
    for rec in records:
        if rec.get("type") == "response" and rec.get("id") == "c1" and rec.get("success"):
            data = rec.get("data")
            if isinstance(data, dict) and isinstance(data.get("commands"), list):
                return r, data["commands"]
    raise ProbeError(f"Pi RPC get_commands failed (exit {r.returncode})")


def pi_diagnostic(bin_path, home, project):
    r, records = pi_rpc(bin_path, home, project,
                        [{"id": "p1", "type": "prompt",
                          "message": "/planning-diagnose"}])
    parts = [rec.get("message") for rec in records
             if rec.get("type") == "extension_ui_request"
             and isinstance(rec.get("message"), str)]
    return r, "\n".join(parts)


# ---- tmux helpers for model-free interactive surface capture ----

def tmux_available():
    return shutil.which("tmux") is not None


def tmux_has_session(name):
    return subprocess.run(["tmux", "has-session", "-t", name], capture_output=True,
                          text=True).returncode == 0


def tmux_stop(name):
    subprocess.run(["tmux", "send-keys", "-t", name, "C-c"], capture_output=True)
    time.sleep(0.2)
    subprocess.run(["tmux", "kill-session", "-t", name], capture_output=True)
    if name in ACTIVE_SESSIONS:
        ACTIVE_SESSIONS.remove(name)


def tmux_start_pi(root, home, project, bin_path):
    session = TMUX_PREFIX + uuid.uuid4().hex[:8]
    kick = Path(root) / f".{session}.sh"
    env = base_env(home)
    clean_names = sorted(
        k for k in os.environ
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k)
        and (k.startswith(("STAGED_PLANNING_", "PI_PLAN_", "ANTIGRAVITY_PLAN_",
                           "AGY_PLAN_", "PLANNING_SUPERVISOR"))
             or k in ("XDG_CONFIG_HOME", "PI_CODING_AGENT_DIR", "CODEX_HOME",
                      "CLAUDE_CONFIG_DIR")))
    unset_line = ("unset " + " ".join(clean_names) + "\n") if clean_names else ""
    kick.write_text(
        "#!/bin/sh\n"
        f"cd {shlex.quote(str(project))} || exit 1\n"
        + unset_line
        + f"export HOME={shlex.quote(str(home))}\n"
        f"export TMPDIR={shlex.quote(str(Path(home) / 'tmp'))}\n"
        "export PI_OFFLINE=1 TERM=xterm-256color\n"
        f"exec {shlex.quote(str(bin_path))} --offline --no-mcp --tui-mode regular\n",
        encoding="utf-8")
    kick.chmod(0o755)
    r = subprocess.run(["tmux", "new-session", "-d", "-s", session, "-x", "140",
                        "-y", "40", str(kick)], capture_output=True, text=True, env=env)
    if r.returncode != 0:
        try:
            kick.unlink()
        except OSError:
            pass
        raise ProbeError("tmux could not start the Pi interactive capture")
    ACTIVE_SESSIONS.append(session)
    return session, kick


def tmux_capture(session, wait_text, timeout):
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        cap = subprocess.run(["tmux", "capture-pane", "-p", "-t", session],
                             capture_output=True, text=True)
        last = cap.stdout
        if wait_text and wait_text in last:
            return last
        time.sleep(0.2)
    return last


def tmux_send(session, text):
    subprocess.run(["tmux", "send-keys", "-t", session, text, "Enter"], check=False)


def capture_pi_collision(root, home, project, bin_path):
    if not tmux_available():
        return None
    session, kick = tmux_start_pi(root, home, project, bin_path)
    try:
        screen = tmux_capture(session, "[Skill warnings]", 10)
        return ('"executing-plans" collision' in screen
                and "skipped" in screen
                and "foreign" in screen and "planning" in screen)
    finally:
        tmux_stop(session)
        try:
            kick.unlink()
        except OSError:
            pass


def capture_pi_reload(root, home, project, bin_path):
    if not tmux_available():
        return None
    session, kick = tmux_start_pi(root, home, project, bin_path)
    try:
        tmux_capture(session, "[Skills]", 8)
        tmux_send(session, "/reload")
        screen = tmux_capture(session, "Reloaded", 8)
        return "Reloaded" in screen and "skills" in screen.lower()
    finally:
        tmux_stop(session)
        try:
            kick.unlink()
        except OSError:
            pass


# ---- lifecycle helpers ----

def seed_profile(home):
    home = Path(home)
    agy_settings = home / ".gemini" / "antigravity-cli" / "settings.json"
    agy_settings.parent.mkdir(parents=True, exist_ok=True)
    agy_settings.write_bytes((FIXTURES / "unrelated-agy-settings.json").read_bytes())
    pi_agent = home / ".pi" / "agent"
    pi_agent.mkdir(parents=True, exist_ok=True)
    (pi_agent / "settings.json").write_bytes(
        (FIXTURES / "unrelated-pi-settings.json").read_bytes())
    (pi_agent / "trust.json").write_bytes(
        (FIXTURES / "unrelated-pi-trust.json").read_bytes())


def snapshot_preferences(home):
    """Bytes of every preserved preference surface: raw files + unrelated Pi keys."""
    home = Path(home)
    out = {}
    agy = home / ".gemini" / "antigravity-cli" / "settings.json"
    out["antigravity-settings"] = agy.read_bytes()
    trust = home / ".pi" / "agent" / "trust.json"
    out["pi-trust"] = trust.read_bytes() if trust.exists() else b""
    doc = pi_settings(home)
    # Only the seeded preference keys are preserved preferences; hosts may add their
    # own bookkeeping keys (packages, lastChangelogVersion) around them.
    seeded = json.loads((FIXTURES / "unrelated-pi-settings.json").read_text(encoding="utf-8"))
    unrelated = {k: doc[k] for k in sorted(seeded) if k in doc}
    out["pi-unrelated-settings"] = json.dumps(
        unrelated, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return out


def run_plan_state(script, project, home, op, rev, opid, payload):
    r = run_proc([sys.executable, "-B", str(script), op, "--repo", str(project),
                  "--expected-revision", str(rev), "--operation-id", opid],
                 project, base_env(home), 60, input_text=json.dumps(payload),
                 what=f"plan-state {op}")
    if r.returncode != 0:
        raise ProbeError(f"plan-state {op} failed: {(r.stdout + r.stderr)[-300:]}")
    try:
        return json.loads(r.stdout)
    except ValueError:
        raise ProbeError(f"plan-state {op} printed invalid JSON")


def write_plan(project, states):
    marks = {"open": " ", "done": "x"}
    body = "# Project Plan: coexist\n\n## Stage 1: Work\n\n"
    body += "### Task 1.1: first\n- **Status:** [%s]\n\n" % marks[states[0]]
    body += "### Task 1.2: second\n- **Status:** [%s]\n\n" % marks[states[1]]
    body += "### Stage 1 Gate\n- [ ] `true`\n"
    (Path(project) / "plan.md").write_text(body, encoding="utf-8")


def git_init_project(project):
    project = Path(project)
    project.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["git", "init", "-q", "--template=", "-b", "run", str(project)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise ProbeError("could not initialise the scratch git project")
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="probe", GIT_AUTHOR_EMAIL="probe@example.invalid",
               GIT_COMMITTER_NAME="probe", GIT_COMMITTER_EMAIL="probe@example.invalid")
    r = subprocess.run(["git", "-C", str(project), "commit", "-q", "--allow-empty",
                        "-m", "base"], capture_output=True, text=True, env=env)
    if r.returncode != 0:
        raise ProbeError("could not create the scratch project's base commit")


def owner_fingerprint(real_home):
    """Hash the invoking user's real host profiles without modifying them."""
    h = hashlib.sha256()
    for rel in (".gemini/config", ".gemini/antigravity-cli/settings.json",
                ".pi/agent/settings.json", ".pi/agent/trust.json"):
        p = Path(real_home) / rel
        try:
            if p.is_file():
                h.update(f"F {rel}\0".encode())
                h.update(hashlib.sha256(p.read_bytes()).hexdigest().encode())
            elif p.is_dir():
                for relp, digest in sorted(tree_hashes(p).items()):
                    h.update(f"D {rel}/{relp}\0{digest}\n".encode())
        except OSError as e:
            raise ProbeError(f"cannot read invoking user's profile {rel}: {e}") from None
    return h.hexdigest()


def progress_case(installed_agy, installed_pi, project, home, done, total):
    """Run both installed trees' renderers and compare them with expected counts."""
    env = base_env(home)
    stdin = json.dumps({"cwd": str(project)})
    agy_text = run_proc([sys.executable, "-B", str(installed_agy / "scripts" / "statusline.py")],
                        project, env, 30, input_text=stdin, what="Antigravity statusline")
    agy_json = run_proc([sys.executable, "-B", str(installed_agy / "skills" / "executing-plans"
                                                   / "scripts" / "plan-progress.py"), "--json"],
                        project, env, 30, input_text=stdin, what="Antigravity renderer")
    pi_json = run_proc([sys.executable, "-B", str(installed_pi / "skills" / "executing-plans"
                                                 / "scripts" / "plan-progress.py"), "--json"],
                       project, env, 30, input_text=stdin, what="Pi renderer")
    problems = []
    if agy_text.returncode != 0:
        problems.append(f"Antigravity statusline exited {agy_text.returncode}")
    if agy_json.returncode != 0:
        problems.append(f"Antigravity renderer exited {agy_json.returncode}")
    if pi_json.returncode != 0:
        problems.append(f"Pi renderer exited {pi_json.returncode}")
    problems += check_progress("agy-statusline", agy_text.stdout, done, total)
    problems += check_progress("json", agy_json.stdout, done, total)
    problems += check_progress("json", pi_json.stdout, done, total)
    agree = False
    if not problems:
        try:
            ga = json.loads(agy_json.stdout).get("groups")
            gp = json.loads(pi_json.stdout).get("groups")
            ga = [g for g in ga if g.get("role") == "pinned"]
            gp = [g for g in gp if g.get("role") == "pinned"]
            if not ga or not gp:
                problems.append("renderer JSON has no pinned plan group")
            else:
                fields = ("done", "total", "task", "phase", "tail", "gate_blocked")
                agree = all(ga[0].get(k) == gp[0].get(k) for k in fields)
                if not agree:
                    problems.append("the two installed trees disagree on the plan row")
        except (ValueError, TypeError, KeyError) as e:
            problems.append(f"could not compare renderer JSON: {e}")
    return {
        "ok": not problems and agree,
        "antigravity": f"{done}/{total}",
        "pi": f"{done}/{total}",
        "agree": agree,
        "problems": problems,
    }


def run_probe(agy_bin, pi_bin, keep=False):
    require_binary(agy_bin, "Antigravity agy CLI")
    require_binary(pi_bin, "Pi CLI")
    if not FIXTURES.is_dir():
        raise ProbeError(f"missing synthetic profile fixtures: {FIXTURES.name}")
    cases = []
    report = {
        "schema": "host-coexistence.v1",
        "status": "failed",
        "cases": cases,
        "collision": {},
        "lifecycle": {},
        "negative_controls": {},
        "cleanup": {},
    }

    def record(case_id, ok, detail=""):
        text = str(detail).replace(str(root), "<isolated>")
        text = text.replace(str(home), "<home>")
        if len(text) > 400:
            text = text[:400] + "…"
        cases.append({"id": case_id, "status": "passed" if ok else "failed",
                      "detail": text})
        if not ok:
            raise ProbeError(f"{case_id}: {text}")

    root = Path(tempfile.mkdtemp(prefix="host-coexistence-",
                                 dir=os.environ.get("TMPDIR") or None))
    real_home = Path(os.environ.get("HOME", str(Path.home())))
    error = None
    cleanup_result = {}
    home = root / "home"
    project = root / "project"
    clone = root / "clone"
    try:
        owner_before = owner_fingerprint(real_home)
        built_before = {"antigravity": tree_hashes(AGY_SRC), "pi": tree_hashes(PI_SRC)}
        # Scratch clone carries copies of the packaged build bytes; the repository's
        # built outputs are never modified.
        agy_src_copy = clone / "plugins" / "antigravity" / "planning"
        pi_src_copy = clone / "packages" / "pi"
        shutil.copytree(AGY_SRC, agy_src_copy,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
        shutil.copytree(PI_SRC, pi_src_copy,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
        seed_profile(home)
        git_init_project(project)
        write_plan(project, ("open", "open"))

        prof_problems = validate_profile(home)
        record("clean profile valid", not prof_problems, str(prof_problems))

        # ---- seeded collision profile ----
        foreign_agy = clone / "foreign-agy"
        foreign_pi = clone / "foreign-pi"
        shutil.copytree(FIXTURES / "foreign-agy", foreign_agy)
        shutil.copytree(FIXTURES / "foreign-pi", foreign_pi)
        r = agy_run(agy_bin, ["plugin", "install", str(foreign_agy)], home, project)
        record("foreign Antigravity skill seeded", r.returncode == 0,
               r.stderr[-200:] or r.stdout[-200:])
        r = pi_run(pi_bin, ["install", str(foreign_pi)], home, project)
        record("foreign Pi skill seeded", r.returncode == 0,
               (r.stderr or r.stdout)[-200:])
        r = agy_run(agy_bin, ["plugin", "install", str(agy_src_copy)], home, project)
        record("planning installed beside foreign Antigravity plugin", r.returncode == 0,
               (r.stderr or r.stdout)[-200:])
        r = pi_run(pi_bin, ["install", str(pi_src_copy)], home, project)
        record("planning installed beside foreign Pi package", r.returncode == 0,
               (r.stderr or r.stdout)[-200:])

        agy_entries = agy_plugins(agy_bin, home, project)
        dupes = detect_duplicate_skills(agy_entries)
        agy_detected = ("executing-plans" in dupes
                        and sorted(dupes["executing-plans"]) == ["foreign", "planning"])
        record("Antigravity lists both owners of the colliding skill", agy_detected,
               f"duplicates={sorted(dupes)}")

        r, commands = pi_commands(pi_bin, home, project)
        winner = "unknown"
        for c in commands:
            if c.get("name") == SKILL_PREFIX + "executing-plans":
                path = (c.get("sourceInfo") or {}).get("path") or ""
                if _under(path, [foreign_pi]):
                    winner = "foreign-pi"
                elif _under(path, [pi_src_copy]):
                    winner = "planning"
        pi_detected = winner == "foreign-pi"
        record("Pi collision winner is the first installed foreign package", pi_detected,
               f"winner={winner}")
        interactive = capture_pi_collision(root, home, project, pi_bin)
        if tmux_available():
            record("Pi interactive startup reports the colliding skill",
                   interactive is True, "collision warning not captured")
        report["collision"] = {
            "antigravity": {"detected": agy_detected, "skill": "executing-plans",
                            "origins": ["foreign", "planning"]},
            "pi": {"detected": pi_detected, "winner": winner,
                   "skill": "executing-plans",
                   "interactive_warning": interactive},
        }

        # ---- start clean: remove the seeded copies and reset to the fixture profile ----
        r = agy_run(agy_bin, ["plugin", "uninstall", "planning"], home, project)
        record("collision planning plugin uninstalls", r.returncode == 0,
               (r.stderr or r.stdout)[-200:])
        r = agy_run(agy_bin, ["plugin", "uninstall", "foreign"], home, project)
        record("foreign Antigravity plugin uninstalls", r.returncode == 0,
               (r.stderr or r.stdout)[-200:])
        r = pi_run(pi_bin, ["remove", str(pi_src_copy)], home, project)
        record("collision planning Pi package removes", r.returncode == 0,
               (r.stderr or r.stdout)[-200:])
        r = pi_run(pi_bin, ["remove", str(foreign_pi)], home, project)
        record("foreign Pi package removes", r.returncode == 0,
               (r.stderr or r.stdout)[-200:])
        shutil.rmtree(home)
        seed_profile(home)
        prefs_initial = snapshot_preferences(home)

        # ---- clean joint install ----
        r = agy_run(agy_bin, ["plugin", "install", str(agy_src_copy)], home, project)
        record("clean Antigravity install", r.returncode == 0,
               (r.stderr or r.stdout)[-200:])
        r = pi_run(pi_bin, ["install", str(pi_src_copy)], home, project)
        record("clean Pi install", r.returncode == 0,
               (r.stderr or r.stdout)[-200:])

        installed_agy = home / ".gemini" / "config" / "plugins" / "planning"
        record("installed Antigravity bytes match the packaged copy",
               installed_agy.is_dir()
               and tree_hashes(installed_agy) == tree_hashes(agy_src_copy))
        record("Antigravity lists exactly one enabled planning plugin",
               len(agy_plugins(agy_bin, home, project)) == 1
               and agy_plugins(agy_bin, home, project)[0].get("name") == "planning"
               and agy_plugins(agy_bin, home, project)[0].get("enabled") is True)
        record("no duplicate Antigravity skill owners in the clean profile",
               not detect_duplicate_skills(agy_plugins(agy_bin, home, project)))
        record("Pi settings reference the copied package bytes",
               pi_sources(home) == [pi_src_copy.resolve()])
        record("Pi package bytes remain unchanged",
               tree_hashes(pi_src_copy) == built_before["pi"])

        r, commands = pi_commands(pi_bin, home, project)
        reg_probs = check_command_registration(commands, [str(pi_src_copy)], True)
        record("Pi loads all planning skills and extension commands from the install",
               not reg_probs, str(reg_probs))
        r, diag = pi_diagnostic(pi_bin, home, project)
        version = json.loads((pi_src_copy / "package.json").read_text())["version"]
        record("Pi diagnostic reports the loaded version and reachable helpers",
               r.returncode == 0 and f"version: {version}" in diag
               and "helpers: reachable" in diag, diag[-240:])

        shared = ("skills/executing-plans/scripts/plan-state.py",
                  "skills/executing-plans/scripts/plan-progress.py",
                  "skills/executing-plans/scripts/run-card.py")
        record("both installed trees ship identical shared core scripts",
               all((installed_agy / rel).read_bytes() == (pi_src_copy / rel).read_bytes()
                   for rel in shared))

        # ---- two-task plan progress from the installed trees ----
        plan_state = installed_agy / "skills" / "executing-plans" / "scripts" / "plan-state.py"
        run_plan_state(plan_state, project, home, "init", 0, "init-1",
                       {"plan": "plan.md", "source": "probe", "scope": "plan"})
        run_plan_state(plan_state, project, home, "transition", 1, "tr-1",
                       {"phase": "task", "stage": 1, "task": "1.1", "task_desc": "first"})
        tick0 = progress_case(installed_agy, pi_src_copy, project, home, 0, 2)
        record("progress 0/2 matches in both installed trees", tick0["ok"],
               str(tick0["problems"]))
        write_plan(project, ("done", "open"))
        run_plan_state(plan_state, project, home, "transition", 2, "tr-2",
                       {"phase": "task", "stage": 1, "task": "1.2", "task_desc": "second"})
        tick1 = progress_case(installed_agy, pi_src_copy, project, home, 1, 2)
        record("progress 1/2 updates in both installed trees", tick1["ok"],
               str(tick1["problems"]))
        write_plan(project, ("done", "done"))
        tick2 = progress_case(installed_agy, pi_src_copy, project, home, 2, 2)
        record("progress 2/2 updates in both installed trees", tick2["ok"],
               str(tick2["problems"]))
        report["lifecycle"]["progress"] = {"0/2": tick0, "1/2": tick1, "2/2": tick2}

        prefs_after_install = snapshot_preferences(home)
        install_pref_probs = compare_preferences(prefs_initial, prefs_after_install)
        record("preferences preserved byte-for-byte after install",
               not install_pref_probs, str(install_pref_probs))

        # ---- upgrade and reload ----
        agy_manifest_p = agy_src_copy / "plugin.json"
        agy_manifest = json.loads(agy_manifest_p.read_text(encoding="utf-8"))
        old_version = agy_manifest.get("version")
        bumped = old_version
        if isinstance(bumped, str) and re.fullmatch(r"\d+\.\d+\.\d+", bumped):
            a, b, c = (int(x) for x in bumped.split("."))
            bumped = f"{a}.{b}.{c + 1}"
        else:
            bumped = "1.0.1"
        agy_manifest["version"] = bumped
        agy_manifest_p.write_text(json.dumps(agy_manifest, indent=2) + "\n", encoding="utf-8")
        r = agy_run(agy_bin, ["plugin", "install", str(agy_src_copy)], home, project)
        agy_entries = agy_plugins(agy_bin, home, project)
        agy_up = (r.returncode == 0 and len(agy_entries) == 1
                  and agy_entries[0].get("version") == bumped
                  and tree_hashes(installed_agy) == tree_hashes(agy_src_copy))
        record("Antigravity upgrade installs the bumped packaged bytes", agy_up,
               f"version={agy_entries[0].get('version') if agy_entries else None}")

        pi_manifest_p = pi_src_copy / "package.json"
        pi_manifest = json.loads(pi_manifest_p.read_text(encoding="utf-8"))
        pi_manifest["version"] = bumped
        pi_manifest_p.write_text(json.dumps(pi_manifest, indent=2) + "\n", encoding="utf-8")
        r, diag = pi_diagnostic(pi_bin, home, project)
        pi_up = r.returncode == 0 and f"version: {bumped}" in diag \
            and "helpers: reachable" in diag
        record("Pi fresh process reports the bumped package version", pi_up, diag[-200:])
        reload_ui = capture_pi_reload(root, home, project, pi_bin)
        if tmux_available():
            record("Pi interactive /reload completes", reload_ui is True,
                   "reload text not captured")
        r, commands = pi_commands(pi_bin, home, project)
        reload_probs = check_command_registration(commands, [str(pi_src_copy)], True)
        record("no duplicate or stale callbacks after reload", not reload_probs,
               str(reload_probs))
        reload_tick = progress_case(installed_agy, pi_src_copy, project, home, 2, 2)
        record("progress remains correct after upgrade/reload", reload_tick["ok"],
               str(reload_tick["problems"]))
        report["lifecycle"]["upgrade"] = {
            "antigravity": {"ok": agy_up, "version": bumped},
            "pi": {"ok": pi_up, "version": bumped},
        }
        report["lifecycle"]["reload"] = {
            "ok": bool(pi_up and not reload_probs and reload_tick["ok"]),
            "interactive_reload": reload_ui,
        }

        # ---- remove in order 1: Antigravity first, Pi survives ----
        r = agy_run(agy_bin, ["plugin", "uninstall", "planning"], home, project)
        agy_after_remove = agy_plugins(agy_bin, home, project)
        pi_comms_r, pi_comms = pi_commands(pi_bin, home, project)
        survivor_pi_ok = pi_comms_r.returncode == 0 and not check_command_registration(
            pi_comms, [str(pi_src_copy)], True)
        pi_render = run_proc(
            [sys.executable, "-B", str(pi_src_copy / "skills" / "executing-plans"
                                        / "scripts" / "plan-progress.py"), "--json"],
            project, base_env(home), 30,
            input_text=json.dumps({"cwd": str(project)}), what="Pi renderer")
        pi_render_ok = not check_progress("json", pi_render.stdout, 2, 2)
        order1_ok = (r.returncode == 0 and not agy_after_remove
                     and not installed_agy.exists() and survivor_pi_ok
                     and pi_render_ok)
        record("removing Antigravity first leaves Pi working", order1_ok,
               f"agy_left={len(agy_after_remove)} pi_ok={survivor_pi_ok} "
               f"pi_render={pi_render_ok}")
        prefs_order1 = compare_preferences(prefs_initial, snapshot_preferences(home))
        record("preferences preserved after removing Antigravity first",
               not prefs_order1, str(prefs_order1))

        # Reinstall Antigravity so Pi can be removed first in order 2.
        r = agy_run(agy_bin, ["plugin", "install", str(agy_src_copy)], home, project)
        agy_reinstalled = agy_plugins(agy_bin, home, project)
        record("Antigravity reinstalls for the reverse removal order",
               r.returncode == 0 and len(agy_reinstalled) == 1
               and agy_reinstalled[0].get("version") == bumped)

        # ---- remove in order 2: Pi first, Antigravity survives ----
        r = pi_run(pi_bin, ["remove", str(pi_src_copy)], home, project)
        pi_after = pi_sources(home)
        r_commands, commands_after = pi_commands(pi_bin, home, project)
        removed_reg_probs = check_command_registration(commands_after, [],
                                                       expect_planning=False)
        agy_survivor = agy_plugins(agy_bin, home, project)
        agy_render = run_proc(
            [sys.executable, "-B", str(installed_agy / "skills" / "executing-plans"
                                        / "scripts" / "plan-progress.py"), "--json"],
            project, base_env(home), 30,
            input_text=json.dumps({"cwd": str(project)}), what="Antigravity renderer")
        agy_render_ok = not check_progress("json", agy_render.stdout, 2, 2)
        agy_survivor_ok = (len(agy_survivor) == 1
                           and agy_survivor[0].get("name") == "planning"
                           and agy_survivor[0].get("version") == bumped
                           and agy_render_ok)
        order2_ok = (r.returncode == 0 and pi_src_copy.resolve() not in pi_after
                     and not removed_reg_probs and agy_survivor_ok)
        record("removing Pi first leaves Antigravity working with no stale callbacks",
               order2_ok,
               f"pi_left={pi_src_copy in pi_after} stale={removed_reg_probs} "
               f"agy={agy_survivor_ok}")
        prefs_order2 = compare_preferences(prefs_initial, snapshot_preferences(home))
        record("preferences preserved after removing Pi first",
               not prefs_order2, str(prefs_order2))
        report["lifecycle"]["remove_order"] = {
            "antigravity_first": {"ok": order1_ok, "survivor": "pi"},
            "pi_first": {"ok": order2_ok, "survivor": "antigravity"},
        }
        report["lifecycle"]["stale_callbacks_absent"] = bool(
            not reload_probs and not removed_reg_probs)
        report["lifecycle"]["stale_callbacks"] = {
            "after_reload": reload_probs,
            "after_remove": removed_reg_probs,
        }

        # Final removal of the surviving Antigravity package.
        r = agy_run(agy_bin, ["plugin", "uninstall", "planning"], home, project)
        record("final Antigravity removal leaves no plugin",
               r.returncode == 0 and not agy_plugins(agy_bin, home, project))
        final_pref_probs = compare_preferences(prefs_initial, snapshot_preferences(home))
        report["lifecycle"]["preferences"] = {
            "ok": not (install_pref_probs or prefs_order1 or prefs_order2
                       or final_pref_probs),
            "byte_equal_surfaces": sorted(prefs_initial),
            "problems": install_pref_probs + prefs_order1 + prefs_order2
            + final_pref_probs,
        }
        record("preference bytes stay preserved through the whole lifecycle",
               report["lifecycle"]["preferences"]["ok"],
               str(report["lifecycle"]["preferences"]["problems"]))

        # ---- simulated missing CLI and broken profile controls ----
        missing_ok = True
        for label, fake in (("agy", root / "no-such-agy"), ("pi", root / "no-such-pi")):
            try:
                require_binary(str(fake), label)
                missing_ok = False
            except ProbeError:
                pass
        broken_home = root / "broken-profile"
        (broken_home / ".gemini" / "antigravity-cli").mkdir(parents=True)
        (broken_home / ".pi" / "agent").mkdir(parents=True)
        shutil.copy(FIXTURES / "broken-agy-settings.json",
                    broken_home / ".gemini" / "antigravity-cli" / "settings.json")
        shutil.copy(FIXTURES / "broken-pi-settings.json",
                    broken_home / ".pi" / "agent" / "settings.json")
        broken_probs = validate_profile(broken_home)
        broken_ok = any("antigravity" in p for p in broken_probs) \
            and any(p.startswith("pi:") for p in broken_probs)
        report["negative_controls"] = {
            "missing_cli_refused": missing_ok,
            "broken_profile_refused": broken_ok,
            "broken_profile_problems": len(broken_probs),
        }
        record("missing CLI and broken profile are simulated and refused",
               missing_ok and broken_ok, str(broken_probs))

        record("the invoking user's real host profiles are unchanged",
               owner_fingerprint(real_home) == owner_before)
        record("repository packaged bytes are unchanged",
               tree_hashes(AGY_SRC) == built_before["antigravity"]
               and tree_hashes(PI_SRC) == built_before["pi"])
    except Exception as e:
        error = e
    finally:
        for session in list(ACTIVE_SESSIONS):
            tmux_stop(session)
        if not keep:
            shutil.rmtree(root, ignore_errors=True)
        leftover = [s for s in ACTIVE_SESSIONS if tmux_has_session(s)]
        cleanup_problems = check_cleanup(root, leftover) if not keep else []
        cleanup_result = {
            "complete": not cleanup_problems,
            "root_removed": not root.exists(),
            "kept": bool(keep),
            "leftover_sessions": leftover,
            "problems": cleanup_problems,
        }

    report["cleanup"] = cleanup_result
    if error is not None:
        raise error if isinstance(error, ProbeError) else ProbeError(str(error))
    if cleanup_result.get("problems"):
        record("cleanup left nothing behind", False, str(cleanup_result["problems"]))
    report["status"] = "passed"
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--json", action="store_true", help="print the full JSON report")
    ap.add_argument("--keep", action="store_true",
                    help="keep the isolated directory for inspection")
    ap.add_argument("--bin-agy", default=shutil.which("agy"))
    ap.add_argument("--bin-pi", default=shutil.which("pi"))
    args = ap.parse_args(argv)
    try:
        report = run_probe(args.bin_agy, args.bin_pi, keep=args.keep)
    except ProbeError as e:
        print(f"host-coexistence: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(f"host-coexistence: {report['status']} — {len(report['cases'])} case(s), "
              f"cleanup={'complete' if report['cleanup'].get('complete') else 'incomplete'}")
        for c in report["cases"]:
            print(f"  {c['status']:<6} {c['id']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
