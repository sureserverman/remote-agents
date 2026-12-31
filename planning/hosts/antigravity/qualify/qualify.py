#!/usr/bin/env python3
"""Qualify the built Antigravity plugin — an offline build sweep and an isolated install run.

Modes:
  qualify.py --check-built [--built DIR] [--bin agy]
      Offline whole-build sweep of hosts/antigravity/host.yaml and the generated
      plugins/antigravity/planning tree: feature rows match hosts/features.yaml and are
      legal; the manifest version matches VERSION and the identity file declares
      planning@staged-planning; every add/ file and override ships; three agent roles
      carry validated native tool arrays with no model pin; all 11 skills stay within
      the measured 24000-byte load limit; every referenced helper, script and reference
      exists; and `agy plugin validate --strict --json` accepts the tree.

  qualify.py --run --home H --workdir D --plugin DIR NAME [--owner-home O]
             [--evidence E] [--bin agy]
      Installs the built plugin into a throwaway HOME with the real `agy` binary and
      compares `agy plugin list --json` with the emitted tree: install, skill and
      agent discovery, hooks (reported separately as pending review when present),
      disable/enable, an upgrade from a bumped copy, a conflicting copy replacing the
      install, uninstall, and that the invoking user's Antigravity config is untouched.
      The runner never answers a hook review prompt; a shipped hook is reported as
      pending separately from the enabled plugin components.

Exit 0 when every case passed, 1 when one failed, 2 on a usage/unjudgeable input.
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
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve()
REPO = HERE.parents[3]
BUILT = REPO / "plugins" / "antigravity" / "planning"
HOST_YAML = REPO / "hosts" / "antigravity" / "host.yaml"
IDENTITY = "planning@staged-planning"
IDENTITY_FILE = "agent-plugin.json"
NATIVE_TOOLS = {"read_file", "write_file", "edit_file", "run_command", "manage_task",
                "search_web", "view_file", "find", "glob", "ls", "ask_question",
                "send_message", "invoke_subagent", "manage_subagents"}
AGENTS = ("architecture-researcher", "code-reviewer", "design-handoff-reproducer",
          "goal-evaluator", "general-worker")
EXAMPLE_LINKS = {
    "skills/workflow-spec/SKILL.md": {"skills/workflow-spec/auth.md"},
    "skills/planning-projects/references/plan-parser.md": {
        "skills/planning-projects/references/name.md"},
}


class Unjudgeable(Exception):
    pass


def yaml_module():
    import yaml
    return yaml


def checkout_root(path):
    r = subprocess.run(["git", "-C", str(path), "rev-parse", "--show-toplevel"],
                       capture_output=True, text=True)
    top = r.stdout.strip()
    return Path(top).resolve() if r.returncode == 0 and top else Path(path).resolve()


def emitted(out):
    sk = sorted(p.parent.name for p in (out / "skills").glob("*/SKILL.md"))
    agents = []
    for p in sorted((out / "agents").glob("*.md")) if (out / "agents").is_dir() else []:
        if p.name == "README.md":
            continue
        m = re.search(r"^name:\s*['\"]?([A-Za-z0-9._-]+)", p.read_text(errors="replace"), re.M)
        agents.append(m.group(1) if m else p.stem)
    hooks = []
    if (out / "hooks.json").is_file():
        try:
            doc = json.loads((out / "hooks.json").read_text(encoding="utf-8"))
            hooks = sorted(doc.keys()) if isinstance(doc, dict) else ["<malformed hooks.json>"]
        except ValueError:
            hooks = ["<malformed hooks.json>"]
    return sk, agents, hooks


def tree_hashes(root):
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        for f in sorted(filenames):
            p = Path(dirpath) / f
            if p.is_file() and not p.suffix in (".pyc", ".pyo"):
                out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def owner_fingerprint(owner):
    h = hashlib.sha256()
    for rel in (Path(".gemini/config"), Path(".gemini/antigravity-cli/settings.json")):
        top = owner / rel
        if top.is_file():
            h.update(f"{rel}\0{hashlib.sha256(top.read_bytes()).hexdigest()}\n".encode())
        elif top.is_dir():
            for p, digest in sorted(tree_hashes(top).items()):
                h.update(f"{rel}/{p}\0{digest}\n".encode())
    return h.hexdigest()


def validate_built(built, bin_path):
    """(ok, report, stderr) from the installed agy strict validator."""
    try:
        r = subprocess.run([str(bin_path), "plugin", "validate", str(built),
                            "--strict", "--json"], capture_output=True, text=True,
                           timeout=120, stdin=subprocess.DEVNULL,
                           env={**os.environ, "TERM": "dumb"})
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Unjudgeable(f"cannot run `{bin_path} plugin validate`: {e}")
    if not r.stdout.strip():
        raise Unjudgeable(f"`{bin_path} plugin validate --json` gave an empty response")
    try:
        report = json.loads(r.stdout)
    except ValueError:
        raise Unjudgeable("`plugin validate --json` did not print JSON")
    return r.returncode == 0, report, r.stderr


def resolve_targets(out, rel, text):
    base = Path(rel).parent
    found = set()
    for m in re.finditer(r"<planning-plugin>/((?:skills|lib|hooks|references)/[A-Za-z0-9_./-]+)",
                         text):
        found.add(m.group(1))
    for m in re.finditer(r"\]\(([^)\s#]+)(?:#[^)]*)?\)", text):
        raw = m.group(1)
        if raw.startswith(("http:", "https:", "mailto:", "#")):
            continue
        if raw.endswith((".py", ".sh", ".md")):
            found.add(os.path.normpath(str(base / raw)))
    return {r for r in found if r and r.split("/")[0] in ("skills", "lib", "hooks", "references")}


FEATURE_PROBES = {
    "skills": ["hosts/antigravity/tests/test-loader.py",
               "hosts/antigravity/tests/test-skills.py"],
    "agents": ["hosts/antigravity/tests/test-loader.py",
               "hosts/antigravity/tests/test-dispatch.py"],
    "review-dispatch": ["hosts/antigravity/tests/test-dispatch.py"],
    "parallel-dispatch": ["hosts/antigravity/tests/test-dispatch.py"],
    "stop-continue": ["hosts/antigravity/tests/test-continue.py",
                      "hosts/antigravity/tests/test-usage.py"],
    "handoff-envelope": ["hosts/antigravity/tests/test-recovery.py",
                         "scripts/tests/test-host-handoff-copies.py",
                         "scripts/tests/test-host-interchange.py"],
    "plan-progress": ["hosts/antigravity/tests/test-view.py",
                      "hosts/antigravity/tests/test-build.py"],
    "statusline": ["hosts/antigravity/tests/test-view.py"],
    "band-pane-mod": ["hosts/antigravity/tests/test-view.py"],
    "design-sync": ["hosts/antigravity/tests/test-claims.py"],
    "context-usage": ["hosts/antigravity/tests/test-usage.py"],
    "run-card": ["hosts/antigravity/tests/test-recovery.py"],
    "commands": ["hosts/antigravity/tests/test-view.py"],
}

FEATURE_COMPONENTS = {
    "skills": ["skills/executing-plans/SKILL.md", "skills/planning-projects/SKILL.md"],
    "agents": ["agents/code-reviewer.md", "agents/architecture-researcher.md",
               "agents/design-handoff-reproducer.md", "agents/goal-evaluator.md",
               "agents/general-worker.md"],
    "review-dispatch": ["scripts/dispatch.py", "agents/code-reviewer.md"],
    "parallel-dispatch": ["scripts/dispatch.py"],
    "stop-continue": ["hooks.json", "scripts/plan-continue.py"],
    "handoff-envelope": ["skills/executing-plans/scripts/handoff-envelope.py"],
    "plan-progress": ["skills/executing-plans/scripts/plan-state.py",
                      "skills/executing-plans/scripts/plan-progress.py"],
    "statusline": ["scripts/statusline.py", "scripts/statusline-install.py"],
    "band-pane-mod": ["scripts/plan-view.py"],
    "design-sync": ["scripts/design-intake.py"],
    "context-usage": ["scripts/usage-capture.py", "scripts/session-bind.py",
                      "skills/executing-plans/scripts/context-usage.py"],
    "run-card": ["scripts/run-card-hook.py"],
    "commands": ["scripts/statusline-install.py",
                 "skills/backlog/SKILL.md", "skills/decisions/SKILL.md",
                 "skills/project-maturity/SKILL.md"],
}

LIVE_UNVERIFIED = {"review-dispatch", "parallel-dispatch", "stop-continue",
                   "statusline", "design-sync", "context-usage", "run-card",
                   "commands", "agents"}
BANNED_CLAIMS = re.compile(
    r"\b(live[- ]?(?:verified|confirmed|proven|certified|validated)"
    r"|(?:verified|confirmed|proven|certified|validated)\s+live"
    r"|works\s+live"
    r"|live\b[^.;]{0,60}\b(?:verified|confirmed|proven|certified|validated|working|works|passed))\b",
    re.I)


def _probe_files(repo):
    out = set()
    for rel in FEATURE_PROBES.values():
        out.update(Path(x).name for x in rel)
    for d in ("hosts/antigravity/tests", "scripts/tests", "scripts/probes"):
        base = Path(repo) / d
        if base.is_dir():
            out.update(x.name for x in base.iterdir() if x.is_file())
    return out


def _check_probe_tokens(fid, note, repo):
    problems = []
    if "probe:" not in note:
        return [f"feature {fid}: positive claim lacks a probe: reference"]
    tail = note.split("probe:", 1)[1]
    for sep in (" — ", " - ", ";"):
        if sep in tail:
            tail = tail.split(sep, 1)[0]
    tokens = [t.strip() for t in tail.split(",") if t.strip()]
    if not tokens:
        return [f"feature {fid}: probe: reference names no probe"]
    known = _probe_files(repo)
    allowed = {Path(x).name for x in FEATURE_PROBES.get(fid, [])}
    matched = False
    for tok in tokens:
        tok = tok.split()[0].strip("`'\"")
        if "/" in tok:
            ok = (Path(repo) / tok).is_file()
        else:
            ok = tok in known
        if not ok:
            problems.append(f"feature {fid}: dead probe referenced in note: {tok}")
        if tok in allowed:
            matched = True
    if not matched:
        problems.append(f"feature {fid}: probe reference does not name a file from its probe coverage")
    return problems


def validate_claim_rows(rows, ids, built, repo, probes=None):
    """Pure claim validation used by --check-built and test-claims."""
    problems = []
    probes = FEATURE_PROBES if probes is None else probes
    ids = list(ids)
    row_ids = [r.get("id") for r in rows if isinstance(r, dict)]
    if len(row_ids) != len(set(row_ids)):
        problems.append("duplicate feature ids in host.yaml claims")
    if sorted(set(row_ids)) != sorted(set(ids)) or len(row_ids) != len(ids):
        problems.append(f"feature rows {row_ids} do not match features.yaml order {ids}")
    for r in rows:
        if not isinstance(r, dict):
            problems.append("feature row is not an object")
            continue
        fid = r.get("id")
        status = r.get("status")
        note = r.get("note") or ""
        if status not in ("native", "equivalent", "inline", "absent"):
            problems.append(f"feature {fid}: bad status {status!r}")
        if not note.strip():
            problems.append(f"feature {fid}: carries no evidence note")
            continue
        if fid not in probes:
            problems.append(f"feature {fid}: no probe coverage entry")
        else:
            for rel in probes[fid]:
                if not (Path(repo) / rel).is_file():
                    problems.append(f"feature {fid}: probe file is missing: {rel}")
            problems.extend(_check_probe_tokens(fid, note, repo))
        for rel in FEATURE_COMPONENTS.get(fid, []):
            if not (Path(built) / rel).is_file():
                problems.append(f"feature {fid}: required component missing: {rel}")
        if status == "absent":
            if not re.search(r"\b(lost|no |not |unavailable|without|none)\b", note, re.I):
                problems.append(f"feature {fid}: absent without a qualified loss note")
        if BANNED_CLAIMS.search(note):
            problems.append(f"feature {fid}: unsupported live claim in note")
        if fid in LIVE_UNVERIFIED and not re.search(
                r"\b(provisional|unverified|blocked|not exercised|offline|unavailable)\b",
                note, re.I):
            problems.append(f"feature {fid}: live behavior must stay qualified/provisional")
    return problems


def validate_docs_claims(built):
    problems = []
    readme = Path(built) / "README.md"
    try:
        text = readme.read_text(encoding="utf-8")
    except OSError as e:
        return [f"README.md cannot be read: {e}"]
    if BANNED_CLAIMS.search(text):
        problems.append("README.md carries an unsupported live claim")
    if ("usage-capture.py --write` must run from the statusLine" in text
            or re.search(r"statusLine command must run[^.\n]*usage-capture\.py --write",
                         text, re.I)
            or re.search(r"must run\s+`?python3[^.\n]*usage-capture\.py --write",
                         text, re.I)):
        problems.append("README.md contradicts the installed statusline.py command")
    if "Claude Design access" in text and "not claimed" not in text:
        problems.append("README.md claims Claude Design access")
    return problems


def check_built(built, bin_path):
    built = Path(built).resolve()
    problems = []
    if not (built / "plugin.json").is_file():
        raise Unjudgeable(f"{built} is not a built plugin (no plugin.json)")
    yaml = yaml_module()
    try:
        host = yaml.safe_load(HOST_YAML.read_text(encoding="utf-8"))
        features = yaml.safe_load((REPO / "hosts" / "features.yaml").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Unjudgeable(f"cannot read host declarations: {e}")
    ids = [f["id"] for f in features.get("features", [])]
    rows = host.get("features", [])
    problems.extend(validate_claim_rows(rows, ids, built, REPO))
    problems.extend(validate_docs_claims(built))

    manifest_path = built / "plugin.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise Unjudgeable(f"plugin.json is not JSON: {e}")
    version = (REPO / "VERSION").read_text(encoding="utf-8").strip()
    if manifest.get("name") != "planning":
        problems.append(f"plugin.json name is {manifest.get('name')!r}, want 'planning'")
    if manifest.get("version") != version:
        problems.append(f"plugin.json version {manifest.get('version')!r} != VERSION {version!r}")
    ident_path = built / IDENTITY_FILE
    if not ident_path.is_file():
        problems.append(f"missing {IDENTITY_FILE} (declared local identity)")
    else:
        try:
            declared = json.loads(ident_path.read_text(encoding="utf-8")).get("id")
            if declared != IDENTITY:
                problems.append(f"{IDENTITY_FILE} declares {declared!r}, want {IDENTITY!r}")
        except ValueError:
            problems.append(f"{IDENTITY_FILE} is not JSON")
    if not (built / "README.md").is_file():
        problems.append("missing README.md")

    # Runtime wiring: every add file and override layer source ships in the build.
    add = REPO / "hosts" / "antigravity" / "add"
    for p in sorted(add.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(add).as_posix()
        if any(x in rel.split("/") for x in ("tests", "fixtures")):
            continue
        target = rel[:-5] if rel.endswith(".tmpl") else rel
        if not (built / target).is_file():
            problems.append(f"add layer file {rel} did not ship as {target}")
    overrides = REPO / "hosts" / "antigravity" / "overrides"
    if overrides.is_dir():
        for p in sorted(overrides.rglob("*")):
            if p.is_file():
                rel = p.relative_to(overrides).as_posix()
                if not (built / rel).is_file():
                    problems.append(f"override {rel} is missing from the build")

    # Roles: three agents with validated native tool arrays and no inherited pins.
    for name in AGENTS:
        p = built / "agents" / f"{name}.md"
        if not p.is_file():
            problems.append(f"missing agent {name}")
            continue
        text = p.read_text(encoding="utf-8")
        if not text.startswith("---\n"):
            problems.append(f"agent {name}: no frontmatter")
            continue
        end = text.find("\n---", 4)
        try:
            fm = yaml.safe_load(text[4:end]) if end > 0 else None
        except Exception as e:
            problems.append(f"agent {name}: invalid YAML frontmatter: {e}")
            continue
        if not isinstance(fm, dict):
            problems.append(f"agent {name}: frontmatter is not a mapping")
            continue
        tools = fm.get("tools")
        if not isinstance(tools, list) or not tools:
            problems.append(f"agent {name}: tools is not a non-empty list")
        else:
            bad = sorted(set(tools) - NATIVE_TOOLS)
            if bad:
                problems.append(f"agent {name}: unknown tools {bad}")
        if fm.get("subagent") is not True or fm.get("mainAgent") is not False:
            problems.append(f"agent {name}: subagent/mainAgent flags are not true/false")
        if fm.get("excludeDefaultComponents") is not True:
            problems.append(f"agent {name}: excludeDefaultComponents is not true")
        for pin in ("model", "effort"):
            if pin in fm:
                problems.append(f"agent {name}: carries an inherited {pin} pin")

    # Skills: names and measured-body load limit.
    skills, agents, hooks = emitted(built)
    core_skills = sorted(p.parent.name for p in
                         (REPO / "core" / "skills").glob("*/SKILL.md"))
    if skills != core_skills:
        problems.append(f"built skills {skills} != core skills {core_skills}")
    limit = host.get("skill_load_max_bytes")
    if not isinstance(limit, int) or limit != 24000:
        problems.append(f"host.yaml skill_load_max_bytes is {limit!r}, want 24000")
    else:
        for s in skills:
            p = built / "skills" / s / "SKILL.md"
            size = len(p.read_bytes())
            if size > limit:
                problems.append(f"skill {s} is {size} B, over the {limit} B load limit")

    # Required helpers and every internal target ships.
    required = ["lib/records_home.py", "lib/plan_parser.py", "lib/staleness.py",
                "hooks/plan_continue_classify.py",
                "skills/executing-plans/scripts/plan-state.py",
                "skills/executing-plans/scripts/plan-progress.py",
                "skills/executing-plans/scripts/context-usage.py",
                "skills/executing-plans/scripts/handoff-envelope.py",
                "skills/executing-plans/scripts/run-card.py",
                "references/handoff-protocol.md", "references/review-catalogs.md",
                "scripts/dispatch.py", "scripts/statusline.py",
                "scripts/statusline-install.py", "scripts/plan-view.py",
                "scripts/design-intake.py", "scripts/session-bind.py",
                "scripts/plan-continue.py", "scripts/run-card-hook.py",
                "scripts/usage-capture.py"]
    for rel in required:
        if not (built / rel).is_file():
            problems.append(f"missing required helper {rel}")
    for p in sorted(built.rglob("*.md")):
        rel = p.relative_to(built).as_posix()
        for target in sorted(resolve_targets(built, rel, p.read_text(encoding="utf-8",
                                                                     errors="replace"))):
            if target in EXAMPLE_LINKS.get(rel, set()):
                continue
            if not (built / target).exists():
                problems.append(f"{rel}: references missing {target}")

    # Real loader validator (strict): treats a warning or error as refusal.
    if bin_path is None or shutil.which(str(bin_path)) is None and not os.access(str(bin_path), os.X_OK):
        raise Unjudgeable(f"{bin_path} not found; the build sweep needs the local agy binary")
    ok, report, err = validate_built(built, bin_path)
    findings = report.get("findings", []) if isinstance(report, dict) else []
    severe = [f for f in findings if f.get("severity") in ("error", "warning")]
    if not ok or severe:
        problems.append("agy plugin validate --strict refused the tree: "
                        + json.dumps(severe or findings)[:500])
    comp = report.get("components", {}) if isinstance(report, dict) else {}
    if comp.get("skills") != 11 or comp.get("agents") != len(AGENTS):
        problems.append(f"validator components {comp} do not match 11 skills / {len(AGENTS)} agents")
    if comp.get("hooks", 0) != len(hooks):
        problems.append(f"validator counted {comp.get('hooks')} hooks, built tree has {len(hooks)}")

    return problems


def wait_unreaped(proc, timeout):
    if not hasattr(os, "waitid"):
        proc.wait(timeout=timeout)
        return
    deadline = time.monotonic() + timeout
    while os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None:
        if time.monotonic() >= deadline:
            raise subprocess.TimeoutExpired(proc.args, timeout)
        time.sleep(0.05)


def kill_session(sid):
    for _ in range(50):
        pids = []
        try:
            entries = os.listdir("/proc")
        except OSError:
            return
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
        for p in pids:
            try:
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass
        if not pids:
            return
        time.sleep(0.1)


def run_host(cmd, cwd, env, timeout=120):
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
    text = out.read_text(errors="replace")
    out.unlink(missing_ok=True)
    return ("timeout" if timed_out else rc), text


class Run:
    def __init__(self, args, plugin, name):
        self.args = args
        self.plugin = Path(plugin).resolve()
        self.name = name
        self.home = Path(args.home).resolve()
        self.work = Path(args.workdir).resolve()
        self.cases = []
        self.pending_hooks = []
        self.inspect = None
        keep = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "TMPDIR") if k in os.environ}
        self.env = {**keep, "HOME": str(self.home), "TERM": "dumb"}

    def record(self, case, ok, detail=""):
        self.cases.append({"case": case, "status": "passed" if ok else "failed",
                           "detail": detail})
        print(f"{'ok  ' if ok else 'FAIL'} {case}" + (f": {detail}" if detail else ""))

    def agy(self, *args, cwd):
        return run_host([str(self.args.bin), *args], cwd, self.env)

    def listed(self, cwd):
        rc, out = self.agy("plugin", "list", "--json", cwd=cwd)
        if rc != 0:
            raise RuntimeError(f"`agy plugin list --json` exit {rc}: {out[:200]}")
        try:
            data = json.loads(out)
        except ValueError:
            raise RuntimeError(f"`agy plugin list --json` printed no JSON: {out[:200]}")
        if not isinstance(data, list):
            raise RuntimeError("`agy plugin list --json` did not print a list")
        return data

    def entries(self, cwd, name=None):
        name = name or self.name
        rows = self.listed(cwd)
        return [e for e in rows if isinstance(e, dict) and e.get("name") == name]

    def entry(self, cwd, name=None):
        hits = self.entries(cwd, name)
        return hits[0] if hits else None

    def one_row(self, cwd, what):
        hits = self.entries(cwd)
        if len(hits) != 1:
            return None, (f"{what}: expected one {self.name} row, listed {len(hits)}: "
                          + ", ".join(str(h.get("path")) for h in hits))
        return hits[0], ""

    def run(self, owner):
        before = owner_fingerprint(owner)
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / ".gemini" / "antigravity-cli").mkdir(parents=True, exist_ok=True)
        sentinel = self.home / ".gemini" / "antigravity-cli" / "settings.json"
        if sentinel.exists():
            sentinel_text = sentinel.read_text(encoding="utf-8")
        else:
            sentinel_text = json.dumps({"unrelatedSetting": "keep-me"}) + "\n"
            sentinel.write_text(sentinel_text)
        self.work.mkdir(parents=True, exist_ok=True)
        repo = self.work / "inspect"
        repo.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", "--template=", str(repo)], env=self.env,
                       check=True, capture_output=True)
        want_sk, want_ag, want_hooks = emitted(self.plugin)
        manifest = json.loads((self.plugin / "plugin.json").read_text(encoding="utf-8"))
        version = manifest.get("version")

        # install
        rc, out = self.agy("plugin", "install", str(self.plugin), cwd=repo)
        target = self.home / ".gemini" / "config" / "plugins" / self.name
        installed_ok = (rc == 0 and target.is_dir()
                        and tree_hashes(target) == tree_hashes(self.plugin))
        try:
            ent, row_why = self.one_row(repo, "install")
        except RuntimeError as e:
            ent, row_why = None, f"{e}; install output: {out.strip()[-200:]}"
        ok_install = (installed_ok and ent is not None and not row_why
                      and ent.get("enabled") is True and ent.get("version") == version
                      and Path(ent.get("path", "")).resolve() == target.resolve())
        self.record("install", ok_install,
                    "" if ok_install else (row_why or
                    ("" if installed_ok else f"install exit {rc}: {out.strip()[-200:]}")))
        if ent is None:
            for case in ("skill-discovery", "agent-discovery", "hooks", "disable-enable",
                         "upgrade", "conflict", "uninstall", "unrelated-settings",
                         "owner-home-untouched"):
                self.record(case, False, "plugin is not listed after install")
            return self.finish(before, owner, sentinel, sentinel_text)

        # listings
        listed_sk = sorted(ent.get("skills") or [])
        listed_ag = sorted(ent.get("agents") or [])
        self.record("skill-discovery", listed_sk == want_sk,
                    "" if listed_sk == want_sk else f"listed {listed_sk}, emitted {want_sk}")
        self.record("agent-discovery", listed_ag == want_ag,
                    "" if listed_ag == want_ag else f"listed {listed_ag}, emitted {want_ag}")

        # hooks: compare the listed names; anything a hook ship needs is reported as
        # pending review separately, never answered or auto-approved.
        listed_hooks = sorted(ent.get("hooks") or [])
        hooks_ok = listed_hooks == want_hooks
        self.record("hooks", hooks_ok,
                    "" if hooks_ok else f"listed {listed_hooks}, emitted {want_hooks}")
        if want_hooks:
            approved = ent.get("hooksApproved") is True or ent.get("trusted") is True
            if not approved:
                self.pending_hooks = list(want_hooks)

        # disable / enable
        rc1, o1 = self.agy("plugin", "disable", self.name, cwd=repo)
        e1 = self.entry(repo)
        rc2, o2 = self.agy("plugin", "enable", self.name, cwd=repo)
        e2 = self.entry(repo)
        de = (rc1 == 0 and e1 is not None and e1.get("enabled") is False
              and rc2 == 0 and e2 is not None and e2.get("enabled") is True)
        self.record("disable-enable", de,
                    "" if de else f"disable exit {rc1}/{o1.strip()[-80:]}, enable exit {rc2}")

        # upgrade: a copy with a bumped version replaces the installed copy
        up = self.work / "upgrade-src"
        if up.exists():
            shutil.rmtree(up)
        shutil.copytree(self.plugin, up, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        bumped = version
        if isinstance(bumped, str) and re.fullmatch(r"\d+\.\d+\.\d+", bumped):
            a, b, c = (int(x) for x in bumped.split("."))
            bumped = f"{a}.{b}.{c + 1}"
        else:
            bumped = "1.0.1"
        up_manifest = json.loads((up / "plugin.json").read_text(encoding="utf-8"))
        up_manifest["version"] = bumped
        (up / "plugin.json").write_text(json.dumps(up_manifest, indent=2) + "\n",
                                        encoding="utf-8")
        rcu, ou = self.agy("plugin", "install", str(up), cwd=repo)
        eu, up_why = self.one_row(repo, "upgrade")
        upgrade_ok = (rcu == 0 and eu is not None and not up_why
                      and eu.get("version") == bumped
                      and Path(eu.get("path", "")).resolve() == target.resolve()
                      and "replaced existing installation" in ou)
        self.record("upgrade", upgrade_ok,
                    "" if upgrade_ok else (up_why or f"install exit {rcu}: {ou.strip()[-200:]}"))

        # conflicting copy: same plugin name, different tree (replaces visibly)
        conflict = self.work / "conflict-src"
        if conflict.exists():
            shutil.rmtree(conflict)
        shutil.copytree(self.plugin, conflict, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        cm = json.loads((conflict / "plugin.json").read_text(encoding="utf-8"))
        cm["version"] = "9.9.9"
        (conflict / "plugin.json").write_text(json.dumps(cm, indent=2) + "\n", encoding="utf-8")
        rcc, oc = self.agy("plugin", "install", str(conflict), cwd=repo)
        ec, c_why = self.one_row(repo, "conflict")
        conflict_ok = (rcc == 0 and ec is not None and not c_why
                       and ec.get("version") == "9.9.9"
                       and Path(ec.get("path", "")).resolve() == target.resolve())
        self.record("conflict", conflict_ok,
                    "" if conflict_ok else (c_why or f"install exit {rcc}: {oc.strip()[-200:]}"))

        # uninstall: remove the plugin, keep unrelated settings untouched
        rcr, orem = self.agy("plugin", "uninstall", self.name, cwd=repo)
        left = self.entries(repo)
        gone = not left and not target.exists()
        uninstall_ok = rcr == 0 and gone
        self.record("uninstall", uninstall_ok,
                    "" if uninstall_ok else (f"rows left: {[r.get('path') for r in left]}; "
                                             f"uninstall exit {rcr}: {orem.strip()[-200:]}"))
        keep_ok = sentinel.is_file() and sentinel.read_text() == sentinel_text
        self.record("unrelated-settings", keep_ok,
                    "" if keep_ok else "unrelated scratch settings was removed or changed")
        return self.finish(before, owner, sentinel, sentinel_text)

    def finish(self, before, owner, sentinel, sentinel_text):
        after = owner_fingerprint(owner)
        self.record("owner-home-untouched", before == after,
                    "" if before == after else "the invoking user's Antigravity config changed")
        status = "passed" if all(c["status"] == "passed" for c in self.cases) else "failed"
        return {"schema": "antigravity-qualify.v1", "status": status, "cases": self.cases,
                "pending_hook_review": self.pending_hooks, "inspect": self.inspect}


def parse(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check-built", action="store_true")
    mode.add_argument("--run", action="store_true")
    ap.add_argument("--built", default=str(BUILT), help="built plugin directory for --check-built")
    ap.add_argument("--home", help="scratch HOME for --run")
    ap.add_argument("--workdir", help="scratch work directory for --run")
    ap.add_argument("--plugin", nargs=2, action="append", metavar=("DIR", "NAME"))
    ap.add_argument("--owner-home")
    ap.add_argument("--evidence", metavar="DIR")
    ap.add_argument("--bin", default="agy")
    args = ap.parse_args(argv)
    if args.run and (not args.home or not args.workdir or not args.plugin):
        ap.error("--run needs --home, --workdir and --plugin DIR NAME")
    if args.check_built and args.plugin:
        ap.error("--plugin is for --run; --check-built sweeps --built")
    return args


def main(argv=None):
    args = parse(argv)
    bin_path = shutil.which(args.bin) or args.bin
    try:
        if args.check_built:
            built = Path(args.built).resolve()
            if not built.is_dir():
                raise Unjudgeable(f"built plugin directory {built} does not exist")
            problems = check_built(built, bin_path)
            if problems:
                print(f"qualify --check-built: {len(problems)} problem(s):", file=sys.stderr)
                for p in problems:
                    print(f"  {p}", file=sys.stderr)
                return 1
            print(f"qualify --check-built: {built} passed feature rows, manifest/identity, "
                  "roles, resource reachability and strict loader validation")
            return 0
        if len(args.plugin) != 1:
            raise Unjudgeable("--run takes exactly one --plugin DIR NAME")
        src, name = args.plugin[0]
        src = Path(src).resolve()
        if not (src / "plugin.json").is_file() or not (src / "skills").is_dir():
            raise Unjudgeable(f"{src} is not a built Antigravity plugin")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
            raise Unjudgeable(f"plugin name {name!r} is not a plugin name")
        owner = Path(args.owner_home or Path.home()).resolve()
        home = Path(args.home).resolve()
        if home == owner:
            raise Unjudgeable(f"--home {home} is the invoking user's own HOME")
        if shutil.which(bin_path) is None and not os.access(bin_path, os.X_OK):
            raise Unjudgeable(f"{bin_path} is not an executable agy binary")
        if args.evidence:
            ev = Path(args.evidence).resolve()
            for root in {REPO, checkout_root(src)}:
                if ev == root or root in ev.parents:
                    raise Unjudgeable(f"--evidence {ev} is inside {root}; results carry scratch paths")
        run = Run(args, src, name)
        evidence = run.run(owner)
    except Unjudgeable as e:
        print(f"qualify: {e}", file=sys.stderr)
        return 2
    except RuntimeError as e:
        print(f"qualify: {e}", file=sys.stderr)
        return 2
    if args.evidence:
        out = Path(args.evidence)
        out.mkdir(parents=True, exist_ok=True)
        (out / "results.json").write_text(json.dumps(evidence, indent=2) + "\n")
    passed = sum(c["status"] == "passed" for c in evidence["cases"])
    failed = len(evidence["cases"]) - passed
    print(f"qualify: {evidence['status']} — {passed} passed, {failed} failed")
    if evidence["pending_hook_review"]:
        print("qualify: hooks pending review (not approved): "
              + ", ".join(evidence["pending_hook_review"]))
    return 0 if evidence["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
