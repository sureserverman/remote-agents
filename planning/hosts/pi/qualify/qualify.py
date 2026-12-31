#!/usr/bin/env python3
"""Qualify the built Pi package — an offline build sweep and an isolated install run.

Modes:
  qualify.py --check-built [--built DIR] [--bin pi]
      Offline whole-build sweep of hosts/pi/host.yaml and the generated packages/pi
      tree: feature rows match hosts/features.yaml and are legal; the explicit pi
      manifest version matches VERSION and agent-plugin.json declares
      planning@staged-planning; every add/ file and override ships; three agent roles
      carry Pi tool names with no inherited pins; all 11 skills fit the measured
      51200-byte / 2000-line read limits; every referenced helper, script and reference
      exists; and an isolated Pi RPC run lists all 11 skill commands plus
      planning-diagnose and reports its helpers reachable.

  qualify.py --run --home H --workdir D --plugin DIR NAME [--owner-home O]
             [--evidence E] [--bin pi]
      Installs the built package into a throwaway HOME with the real `pi` binary and
      checks the installed provenance and extension commands: install, isolated RPC
      listing and diagnostics, an in-place source upgrade observed by the diagnostic
      command, a conflicting copy that shows two registrations then cleans up,
      uninstall, preservation of unrelated scratch settings, an untouched package
      source tree, and an untouched invoking owner profile.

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
BUILT = REPO / "packages" / "pi"
HOST_YAML = REPO / "hosts" / "pi" / "host.yaml"
IDENTITY = "planning@staged-planning"
IDENTITY_FILE = "agent-plugin.json"
PI_TOOLS = {"read", "bash", "edit", "write", "grep", "find", "ls"}
AGENTS = ("architecture-researcher", "code-reviewer", "design-handoff-reproducer",
          "goal-evaluator", "general-worker")
SKILL_CMD = "skill" + ":"
VIEW_COMMANDS = ("plan-view", "backlog", "decisions", "project-maturity")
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


def under(path, root):
    try:
        return Path(path).resolve().is_relative_to(Path(root).resolve())
    except (OSError, ValueError):
        return False


def emitted(out):
    skills = sorted(p.parent.name for p in (out / "skills").glob("*/SKILL.md"))
    agents = []
    for p in sorted((out / "agents").glob("*.md")) if (out / "agents").is_dir() else []:
        if p.name == "README.md":
            continue
        m = re.search(r"^name:\s*['\"]?([A-Za-z0-9._-]+)", p.read_text(errors="replace"), re.M)
        agents.append(m.group(1) if m else p.stem)
    try:
        manifest = json.loads((out / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = {}
    version = manifest.get("version") if isinstance(manifest, dict) else None
    return skills, agents, version


def tree_hashes(root):
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        for f in sorted(filenames):
            p = Path(dirpath) / f
            if p.is_file() and p.suffix not in (".pyc", ".pyo"):
                out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def owner_fingerprint(owner):
    h = hashlib.sha256()
    base = Path(owner) / ".pi" / "agent"
    for rel in ("settings.json", "trust.json"):
        p = base / rel
        if p.is_file():
            h.update(f"{rel}\0{hashlib.sha256(p.read_bytes()).hexdigest()}\n".encode())
    ext = base / "extensions"
    if ext.is_dir():
        for p, digest in sorted(tree_hashes(ext).items()):
            h.update(f"extensions/{p}\0{digest}\n".encode())
    return h.hexdigest()


def resolve_targets(out, rel, text):
    base = Path(rel).parent
    found = set()
    for m in re.finditer(r"<planning-plugin>/((?:skills|lib|hooks|references|scripts)/[A-Za-z0-9_./-]+)",
                         text):
        found.add(m.group(1))
    for m in re.finditer(r"\]\(([^)\s#]+)(?:#[^)]*)?\)", text):
        raw = m.group(1)
        if raw.startswith(("http:", "https:", "mailto:", "#")):
            continue
        if raw.endswith((".py", ".sh", ".md")):
            found.add(os.path.normpath(str(base / raw)))
    for m in re.finditer(r"`((?:skills|lib|hooks|references|scripts)/[A-Za-z0-9_./-]+\.(?:py|sh|md))`",
                         text):
        raw = m.group(1)
        cands = [raw, os.path.normpath(str(base / raw))]
        found.add(next((c for c in cands if (out / c).exists()), raw))
    for m in re.finditer(r"`((?:\.\./)+[A-Za-z0-9_./-]+\.(?:py|sh|md))`", text):
        raw = os.path.normpath(str(base / m.group(1)))
        if not raw.startswith(".."):
            found.add(raw)
    return {r for r in found if r and r.split("/")[0] in
            ("skills", "lib", "hooks", "references", "scripts")}


FEATURE_COMPONENTS = {
    "skills": ["skills/executing-plans/SKILL.md", "skills/planning-projects/SKILL.md"],
    "agents": ["agents/code-reviewer.md", "agents/architecture-researcher.md",
               "agents/design-handoff-reproducer.md", "agents/goal-evaluator.md",
               "agents/general-worker.md"],
    "review-dispatch": ["agents/code-reviewer.md", "src/dispatch.ts"],
    "parallel-dispatch": ["src/dispatch.ts"],
    "stop-continue": ["src/continue.ts", "src/index.ts",
                      "hooks/plan_continue_classify.py"],
    "handoff-envelope": ["skills/executing-plans/scripts/handoff-envelope.py",
                         "references/handoff-protocol.md"],
    "plan-progress": ["skills/executing-plans/scripts/plan-state.py",
                      "skills/executing-plans/scripts/plan-progress.py"],
    "statusline": ["src/view.ts", "src/index.ts"],
    "band-pane-mod": ["src/view.ts", "src/index.ts"],
    "design-sync": ["scripts/design-intake.py",
                    "skills/applying-design-handoff/scripts/validate-handoff-pack.py"],
    "context-usage": ["src/telemetry.ts",
                      "skills/executing-plans/scripts/context-usage.py"],
    "run-card": ["src/recovery.ts", "skills/executing-plans/scripts/run-card.py"],
    "commands": ["src/index.ts", "src/view.ts"],
}

FEATURE_PROBES = {
    "skills": ["hosts/pi/tests/test-loader.py", "hosts/pi/tests/test-build.py"],
    "agents": ["hosts/pi/tests/test-build.py", "hosts/pi/tests/test-dispatch.py"],
    "review-dispatch": ["hosts/pi/tests/test-dispatch.py"],
    "parallel-dispatch": ["hosts/pi/tests/test-dispatch.py"],
    "stop-continue": ["hosts/pi/tests/test-continue.py"],
    "handoff-envelope": ["hosts/pi/tests/test-recovery.py",
                         "scripts/tests/test-host-handoff-copies.py",
                         "scripts/tests/test-host-interchange.py"],
    "plan-progress": ["hosts/pi/tests/test-view.py", "hosts/pi/tests/test-build.py"],
    "statusline": ["hosts/pi/tests/test-view.py"],
    "band-pane-mod": ["hosts/pi/tests/test-view.py"],
    "design-sync": ["hosts/pi/tests/test-claims.py"],
    "context-usage": ["hosts/pi/tests/test-usage.py"],
    "run-card": ["hosts/pi/tests/test-recovery.py"],
    "commands": ["hosts/pi/tests/test-view.py"],
}

LIVE_UNVERIFIED = {
    "skills", "agents", "review-dispatch", "parallel-dispatch", "stop-continue",
    "handoff-envelope", "plan-progress", "statusline", "band-pane-mod", "design-sync",
    "context-usage", "run-card", "commands",
}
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
    for d in ("hosts/pi/tests", "scripts/tests", "scripts/probes"):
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
        if Path(tok).name in allowed:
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
    if "Claude Design" in text and "not claimed" not in text:
        problems.append("README.md claims Claude Design access")
    if "generic MCP" in text.lower() and "not a design connector" not in text.lower():
        problems.append("README.md treats generic MCP support as a design connector")
    return problems


def validate_feature_rows(rows, ids, built, repo):
    problems = []
    ids = list(ids)
    row_ids = [r.get("id") for r in rows if isinstance(r, dict)]
    if len(row_ids) != len(set(row_ids)):
        problems.append("duplicate feature ids in host.yaml claims")
    if row_ids != ids:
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
        if "probe:" in note:
            tail = note.split("probe:", 1)[1]
            for sep in (" — ", " - ", ";"):
                if sep in tail:
                    tail = tail.split(sep, 1)[0]
            for tok in [t.strip().strip("`'\"") for t in tail.split(",") if t.strip()]:
                tok = tok.split()[0]
                if "/" in tok:
                    ok = (Path(repo) / tok).is_file()
                else:
                    ok = any((Path(repo) / d / tok).is_file()
                             for d in ("hosts/pi/tests", "scripts/tests", "scripts/probes"))
                    if not ok:
                        ok = any((Path(repo) / "core" / "skills").glob(
                            f"*/tests/{tok}"))
                if not ok:
                    problems.append(f"feature {fid}: dead probe referenced in note: {tok}")
        if status == "absent":
            if not re.search(r"\b(lost|no |not |unavailable|without|none)\b", note, re.I):
                problems.append(f"feature {fid}: absent without a qualified loss note")
        if status != "absent":
            for rel in FEATURE_COMPONENTS.get(fid, []):
                if not (Path(built) / rel).is_file():
                    problems.append(f"feature {fid}: required component missing: {rel}")
    return problems


def pi_env(home, agent_dir=None, extra=None):
    env = {"HOME": str(home), "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
           "TERM": "dumb", "LANG": os.environ.get("LANG", "C.UTF-8"),
           "LC_ALL": os.environ.get("LC_ALL", "C.UTF-8"),
           "TMPDIR": str(Path(home) / "tmp"), "PI_OFFLINE": "1"}
    os.makedirs(env["TMPDIR"], exist_ok=True)
    if agent_dir is not None:
        env["PI_CODING_AGENT_DIR"] = str(agent_dir)
    if extra:
        env.update(extra)
    return env


def run_pi(bin_path, args, home, timeout, cwd, agent_dir, input_text=None):
    try:
        proc = subprocess.run([str(bin_path), *args], cwd=str(cwd),
                              env=pi_env(home, agent_dir), input=input_text,
                              capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"`pi {' '.join(args[:2])}` timed out after {timeout}s")
    except OSError as e:
        raise Unjudgeable(f"cannot run `{bin_path}`: {e}")
    return proc


def rpc(bin_path, home, agent_dir, cwd, commands, timeout=60):
    payload = "".join(json.dumps(c) + "\n" for c in commands)
    proc = run_pi(bin_path, ["--offline", "--no-mcp", "--mode", "rpc", "--no-session"],
                  home, timeout, cwd, agent_dir, input_text=payload)
    records = []
    for line in proc.stdout.splitlines():
        try:
            records.append(json.loads(line))
        except ValueError:
            continue
    return proc, records


def command_names(records, cid="c1"):
    for rec in records:
        if rec.get("type") == "response" and rec.get("id") == cid \
                and rec.get("success") and isinstance(rec.get("data"), dict):
            return [c.get("name") for c in rec["data"].get("commands", []) if isinstance(c, dict)]
    return None


def diagnostic_text(records):
    parts = []
    for rec in records:
        if rec.get("type") == "extension_ui_request" and isinstance(rec.get("message"), str):
            parts.append(rec["message"])
    return "\n".join(parts)


def check_built(built, bin_path):
    built = Path(built).resolve()
    problems = []
    if not (built / "package.json").is_file():
        raise Unjudgeable(f"{built} is not a built Pi package (no package.json)")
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

    try:
        manifest = json.loads((built / "package.json").read_text(encoding="utf-8"))
    except ValueError as e:
        raise Unjudgeable(f"package.json is not JSON: {e}")
    version = (REPO / "VERSION").read_text(encoding="utf-8").strip()
    if manifest.get("name") != "pi-staged-planning":
        problems.append(f"package.json name is {manifest.get('name')!r}, want 'pi-staged-planning'")
    if manifest.get("version") != version:
        problems.append(f"package.json version {manifest.get('version')!r} != VERSION {version!r}")
    if "pi-package" not in (manifest.get("keywords") or []):
        problems.append("package.json keywords lack pi-package")
    if (manifest.get("engines") or {}).get("pi") != "1.11.0":
        problems.append(f"package.json engines pi is {(manifest.get('engines') or {}).get('pi')!r}, "
                        "want tested version 1.11.0")
    pi_manifest = manifest.get("pi") or {}
    if pi_manifest.get("extensions") != ["./src/index.ts"]:
        problems.append(f"pi.extensions is {pi_manifest.get('extensions')!r}")
    if pi_manifest.get("skills") != ["./skills"]:
        problems.append(f"pi.skills is {pi_manifest.get('skills')!r}")
    if manifest.get("dependencies"):
        problems.append("package.json must not carry third-party dependencies")
    for pkg in ("@earendil-works/pi-coding-agent", "typebox"):
        if (manifest.get("peerDependencies") or {}).get(pkg) != "*":
            problems.append(f"package.json peerDependencies lacks {pkg}: *")
    for needed in ("src/", "skills/", "agents/", "hooks/", "lib/", "references/",
                   "README.md", "LICENSE", "agent-plugin.json"):
        if needed not in (manifest.get("files") or []):
            problems.append(f"package.json files lacks {needed}")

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

    # Runtime wiring: every add/ file and override ships.
    add = REPO / "hosts" / "pi" / "add"
    for p in sorted(add.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(add).as_posix()
        if any(x in rel.split("/") for x in ("tests", "fixtures")):
            continue
        target = rel[:-5] if rel.endswith(".tmpl") else rel
        if not (built / target).is_file():
            problems.append(f"add layer file {rel} did not ship as {target}")
    overrides = REPO / "hosts" / "pi" / "overrides"
    if overrides.is_dir():
        for p in sorted(overrides.rglob("*")):
            if p.is_file():
                rel = p.relative_to(overrides).as_posix()
                if not (built / rel).is_file():
                    problems.append(f"override {rel} is missing from the build")
    entry = built / "src" / "index.ts"
    if not entry.is_file():
        problems.append("missing extension entry src/index.ts")
    else:
        src = entry.read_text(encoding="utf-8")
        for needle in ("import.meta.url", "packageRoot", "registerCommand",
                       "incompatible Pi extension API"):
            if needle not in src:
                problems.append(f"src/index.ts lacks {needle!r}")

    # Roles: five agents with Pi tool names and no inherited pins.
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
        elif sorted(set(tools) - PI_TOOLS):
            problems.append(f"agent {name}: unknown Pi tools {sorted(set(tools) - PI_TOOLS)}")
        if name == "code-reviewer" and tools is not None \
                and set(tools) != {"read", "grep", "find", "ls"}:
            problems.append(f"agent code-reviewer tools are {tools!r}")
        for pin in ("model", "effort"):
            if pin in fm:
                problems.append(f"agent {name}: carries an inherited {pin} pin")
        for bad in ("subagent", "mainAgent", "excludeDefaultComponents"):
            if bad in fm:
                problems.append(f"agent {name}: carries Antigravity-only field {bad}")

    # Skills: names and measured load limits.
    skills, agents, _ = emitted(built)
    core_skills = sorted(p.parent.name for p in (REPO / "core" / "skills").glob("*/SKILL.md"))
    if skills != core_skills:
        problems.append(f"built skills {skills} != core skills {core_skills}")
    limit_b = host.get("skill_load_max_bytes")
    limit_l = host.get("skill_load_max_lines")
    if limit_b != 51200 or limit_l != 2000:
        problems.append(f"host.yaml budgets are {limit_b!r} bytes / {limit_l!r} lines, "
                        "want 51200 / 2000")
    else:
        for s in skills:
            p = built / "skills" / s / "SKILL.md"
            data = p.read_bytes()
            if len(data) > limit_b:
                problems.append(f"skill {s} is {len(data)} B, over {limit_b} B")
            if len(p.read_text(encoding="utf-8").splitlines()) > limit_l:
                problems.append(f"skill {s} is over {limit_l} lines")

    required = ["src/dispatch.ts", "src/telemetry.ts", "src/continue.ts", "src/recovery.ts",
                "src/view.ts", "scripts/design-intake.py",
                "lib/records_home.py", "lib/plan_parser.py", "lib/staleness.py",
                "hooks/plan_continue_classify.py",
                "skills/executing-plans/scripts/plan-state.py",
                "skills/executing-plans/scripts/plan-progress.py",
                "skills/executing-plans/scripts/context-usage.py",
                "skills/executing-plans/scripts/handoff-envelope.py",
                "skills/executing-plans/scripts/run-card.py",
                "references/handoff-protocol.md", "references/review-catalogs.md",
                "references/records-resolver.md", "src/index.ts", "agent-plugin.json"]
    for rel in required:
        if not (built / rel).is_file():
            problems.append(f"missing required helper {rel}")
    for p in sorted(built.rglob("*.md")):
        rel = p.relative_to(built).as_posix()
        if rel == "README.md":
            continue
        for target in sorted(resolve_targets(built, rel, p.read_text(encoding="utf-8",
                                                                     errors="replace"))):
            if target in EXAMPLE_LINKS.get(rel, set()) or "/tests/" in f"/{target}" \
                    or target == "scripts/run-tests.sh":
                continue
            if not (built / target).exists():
                problems.append(f"{rel}: references missing {target}")

    # Real Pi loader: isolated RPC lists every skill command and the diagnostic command.
    if bin_path is None or (shutil.which(str(bin_path)) is None
                            and not os.access(str(bin_path), os.X_OK)):
        raise Unjudgeable(f"{bin_path} not found; the build sweep needs the local pi binary")
    with tempfile.TemporaryDirectory(prefix="pi-qualify-check-") as t:
        home = Path(t) / "home"
        agent = home / ".pi" / "agent"
        agent.mkdir(parents=True)
        project = Path(t) / "project"
        project.mkdir()
        (agent / "settings.json").write_text(json.dumps({
            "defaultProjectTrust": "never", "packages": [str(built)]}), encoding="utf-8")
        proc, records = rpc(bin_path, home, agent, project, [
            {"id": "c1", "type": "get_commands"},
            {"id": "p1", "type": "prompt", "message": "/planning-diagnose"},
        ])
        names = command_names(records)
        expected = ({SKILL_CMD + s for s in skills}
                    | {"planning-diagnose", *VIEW_COMMANDS})
        if proc.returncode != 0 or not names:
            problems.append(f"isolated Pi RPC failed (exit {proc.returncode}): "
                            f"{(proc.stderr or proc.stdout)[-300:]}")
        else:
            missing = sorted(expected - set(names))
            if missing:
                problems.append(f"isolated Pi RPC lacks commands {missing}")
            diag = diagnostic_text(records)
            if "helpers: reachable" not in diag or "missing:" in diag \
                    or f"version: {version}" not in diag:
                problems.append(f"planning-diagnose did not report reachable helpers and "
                                f"version {version}: {diag[-200:]!r}")
            if "ask_owner" not in diag or "planning_dispatch" not in diag or "tools:" not in diag:
                problems.append("planning-diagnose did not list ask_owner and planning_dispatch")
            if "command error:" in diag:
                problems.append(f"planning-diagnose reported a command registration error: {diag[-200:]!r}")
            if not all(name in diag for name in ("planning-diagnose", *VIEW_COMMANDS)):
                problems.append(f"planning-diagnose did not list the installed view commands: {diag[-200:]!r}")
            for rec in records:
                if rec.get("type") == "response" and rec.get("id") == "c1":
                    for cmd in (rec.get("data") or {}).get("commands", []):
                        info = cmd.get("sourceInfo") or {}
                        if cmd.get("source") == "extension" \
                                and cmd.get("name") in {"planning-diagnose", *VIEW_COMMANDS}:
                            if not under(info.get("path") or "", built):
                                problems.append(f"extension command {cmd.get('name')} origin is outside the build")
                        if cmd.get("source") == "skill" and not under(info.get("path") or "", built):
                            problems.append(f"skill command {cmd.get('name')} origin is outside the build")
    return problems


class Run:
    def __init__(self, args, plugin, name):
        self.args = args
        self.plugin = Path(plugin).resolve()
        self.name = name
        self.home = Path(args.home).resolve()
        self.work = Path(args.workdir).resolve()
        self.agent = self.home / ".pi" / "agent"
        self.cases = []
        self.pending_trust = []

    def record(self, case, ok, detail=""):
        self.cases.append({"case": case, "status": "passed" if ok else "failed",
                           "detail": detail})
        print(f"{'ok  ' if ok else 'FAIL'} {case}" + (f": {detail}" if detail else ""))

    def env(self, home=None):
        h = Path(home or self.home)
        a = h / ".pi" / "agent"
        return pi_env(h, a)

    def install(self, source, home=None, cwd=None):
        h = Path(home or self.home)
        return run_pi(self.args.bin, ["install", str(source)], h, 120, cwd or self.work,
                      h / ".pi" / "agent")

    def remove(self, source, home=None, cwd=None):
        h = Path(home or self.home)
        return run_pi(self.args.bin, ["remove", str(source)], h, 120, cwd or self.work,
                      h / ".pi" / "agent")

    def settings(self, home=None):
        h = Path(home or self.home)
        p = h / ".pi" / "agent" / "settings.json"
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise RuntimeError(f"{p} is unreadable after Pi command: {e}")
        return doc

    def sources(self, doc, home=None):
        h = Path(home or self.home)
        agent = h / ".pi" / "agent"
        out = []
        for entry in doc.get("packages") or []:
            src = entry if isinstance(entry, str) else entry.get("source")
            if not isinstance(src, str):
                continue
            p = Path(os.path.expanduser(src))
            if not p.is_absolute():
                p = agent / p
            out.append(p.resolve())
        return out

    def run(self, owner):
        before = owner_fingerprint(owner)
        self.home.mkdir(parents=True, exist_ok=True)
        self.agent.mkdir(parents=True, exist_ok=True)
        settings_path = self.agent / "settings.json"
        if settings_path.exists():
            try:
                self.expected_unrelated = json.loads(settings_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self.expected_unrelated = {"unrelatedSetting": "keep-me", "theme": "dark"}
        else:
            self.expected_unrelated = {"unrelatedSetting": "keep-me", "theme": "dark"}
            settings_path.write_text(json.dumps(self.expected_unrelated) + "\n",
                                     encoding="utf-8")
        self.work.mkdir(parents=True, exist_ok=True)
        repo = self.work / "inspect"
        repo.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", "--template=", str(repo)],
                       env=self.env(), check=True, capture_output=True)
        want_sk, want_ag, version = emitted(self.plugin)
        plugin_before = tree_hashes(self.plugin)

        # install the actual shipped directory
        ir = self.install(self.plugin, cwd=repo)
        installed = False
        try:
            doc = self.settings()
            srcs = self.sources(doc)
            installed = self.plugin in srcs
            ok = (ir.returncode == 0 and installed
                  and doc.get("unrelatedSetting") == "keep-me")
            self.record("install", ok,
                        "" if ok else f"install exit {ir.returncode}, sources {srcs}")
        except RuntimeError as e:
            self.record("install", False, f"{e}; install exit {ir.returncode}: "
                                          f"{(ir.stderr or ir.stdout)[-200:]}")
        if not installed:
            for case in ("rpc-provenance", "upgrade", "conflict", "uninstall",
                         "unrelated-settings", "source-untouched", "owner-home-untouched"):
                self.record(case, False, "package is not installed after install")
            return self.finish(before, owner)

        # isolated RPC provenance and diagnostics
        proc, records = rpc(self.args.bin, self.home, self.agent, repo, [
            {"id": "c1", "type": "get_commands"},
            {"id": "p1", "type": "prompt", "message": "/planning-diagnose"},
        ])
        names = command_names(records) or []
        diag = diagnostic_text(records)
        expected = ({SKILL_CMD + s for s in want_sk}
                    | {"planning-diagnose", *VIEW_COMMANDS})
        origin = None
        command_origins = {}
        for rec in records:
            if rec.get("type") == "response" and rec.get("id") == "c1":
                for cmd in (rec.get("data") or {}).get("commands", []):
                    if cmd.get("source") == "extension" and cmd.get("name") in {
                            "planning-diagnose", *VIEW_COMMANDS}:
                        command_origins[cmd.get("name")] = (cmd.get("sourceInfo") or {}).get("path")
                    if cmd.get("name") == "planning-diagnose":
                        origin = (cmd.get("sourceInfo") or {}).get("path")
        prov_ok = (proc.returncode == 0 and expected <= set(names)
                   and origin and under(origin, self.plugin)
                   and all(cmd in command_origins and under(command_origins[cmd] or "", self.plugin)
                           for cmd in VIEW_COMMANDS)
                   and "command error:" not in diag
                   and "ask_owner" in diag and "planning_dispatch" in diag
                   and "tools:" in diag
                   and "helpers: reachable" in diag and "missing:" not in diag
                   and f"version: {version}" in diag)
        self.record("rpc-provenance", bool(prov_ok),
                    "" if prov_ok else f"exit {proc.returncode}, missing "
                    f"{sorted(expected - set(names))}, origin {origin}, diag {diag[-160:]!r}")

        # upgrade in a separate scratch profile: install a copy, then bump its
        # package.json in place and observe the new version through the real loader.
        up_home = self.work / "upgrade-home"
        (up_home / ".pi" / "agent").mkdir(parents=True, exist_ok=True)
        up_src = self.work / "upgrade-src"
        if up_src.exists():
            shutil.rmtree(up_src)
        shutil.copytree(self.plugin, up_src, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        up_install = self.install(up_src, home=up_home, cwd=repo)
        bumped = version
        if isinstance(bumped, str) and re.fullmatch(r"\d+\.\d+\.\d+", bumped):
            a, b, c = (int(x) for x in bumped.split("."))
            bumped = f"{a}.{b}.{c + 1}"
        else:
            bumped = "1.0.1"
        up_manifest = json.loads((up_src / "package.json").read_text(encoding="utf-8"))
        up_manifest["version"] = bumped
        (up_src / "package.json").write_text(json.dumps(up_manifest, indent=2) + "\n",
                                             encoding="utf-8")
        up_proc, up_records = rpc(self.args.bin, up_home, up_home / ".pi" / "agent", repo,
                                  [{"id": "p1", "type": "prompt",
                                    "message": "/planning-diagnose"}])
        up_diag = diagnostic_text(up_records)
        up_sources = self.sources(self.settings(up_home), home=up_home)
        up_remove = self.remove(up_src, home=up_home, cwd=repo)
        up_after = self.sources(self.settings(up_home), home=up_home) \
            if (up_home / ".pi" / "agent" / "settings.json").is_file() else []
        up_ok = (up_install.returncode == 0 and up_proc.returncode == 0
                 and f"version: {bumped}" in up_diag and "helpers: reachable" in up_diag
                 and up_sources == [up_src.resolve()] and up_remove.returncode == 0
                 and up_src.resolve() not in up_after)
        self.record("upgrade", up_ok,
                    "" if up_ok else f"install {up_install.returncode}, bumped {bumped}, "
                    f"diag {up_diag[-160:]!r}, sources {up_sources}, remove "
                    f"{up_remove.returncode}")

        # conflicting copy: a second local package with the same name shows two
        # extension registrations; removing it leaves one again.
        conf_src = self.work / "conflict-src"
        if conf_src.exists():
            shutil.rmtree(conf_src)
        shutil.copytree(self.plugin, conf_src, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        conf_manifest = json.loads((conf_src / "package.json").read_text(encoding="utf-8"))
        conf_manifest["version"] = "9.9.9"
        (conf_src / "package.json").write_text(json.dumps(conf_manifest, indent=2) + "\n",
                                               encoding="utf-8")
        conf_install = self.install(conf_src, cwd=repo)
        conf_sources = self.sources(self.settings())
        cproc, crecords = rpc(self.args.bin, self.home, self.agent, repo,
                              [{"id": "c1", "type": "get_commands"}])
        cstderr = cproc.stderr or ""
        conflict_visible = (cproc.returncode != 0 and "conflicts with" in cstderr
                            and str(self.plugin) in cstderr and str(conf_src.resolve()) in cstderr)
        conf_remove = self.remove(conf_src, cwd=repo)
        back_sources = self.sources(self.settings())
        proc2, records2 = rpc(self.args.bin, self.home, self.agent, repo,
                              [{"id": "c1", "type": "get_commands"}])
        names2 = command_names(records2) or []
        conf_ok = (conf_install.returncode == 0
                   and conf_src.resolve() in conf_sources
                   and self.plugin in conf_sources
                   and conflict_visible
                   and conf_remove.returncode == 0
                   and back_sources == [self.plugin]
                   and [n for n in names2 if n and n.startswith("planning-diagnose")]
                   == ["planning-diagnose"])
        self.record("conflict", conf_ok,
                    "" if conf_ok else f"install {conf_install.returncode}, sources "
                    f"{conf_sources}, conflict visible {conflict_visible} (exit {cproc.returncode}: "
                    f"{cstderr[-200:]!r}), back {back_sources}, "
                    f"after-register {[n for n in names2 if n and n.startswith('planning-diagnose')]}")

        # uninstall: remove the package, keep unrelated settings untouched
        rm = self.remove(self.plugin, cwd=repo)
        after_sources = self.sources(self.settings())
        uproc, urecords = rpc(self.args.bin, self.home, self.agent, repo,
                              [{"id": "c1", "type": "get_commands"}])
        unames = command_names(urecords) or []
        uninstall_ok = (rm.returncode == 0 and self.plugin not in after_sources
                        and not any(n and n.startswith("planning-diagnose") for n in unames)
                        and not any(n and n.startswith(SKILL_CMD) for n in unames))
        self.record("uninstall", uninstall_ok,
                    "" if uninstall_ok else f"remove exit {rm.returncode}, sources "
                    f"{after_sources}, commands {unames[:4]}")
        final = self.settings()
        keep_ok = all(final.get(k) == v for k, v in self.expected_unrelated.items())
        self.record("unrelated-settings", keep_ok,
                    "" if keep_ok else "unrelated scratch settings were removed or changed")
        self.record("source-untouched", tree_hashes(self.plugin) == plugin_before,
                    "" if tree_hashes(self.plugin) == plugin_before
                    else "installing or removing changed the package source tree")
        return self.finish(before, owner)

    def finish(self, before, owner):
        after = owner_fingerprint(owner)
        self.record("owner-home-untouched", before == after,
                    "" if before == after else "the invoking user's Pi config changed")
        status = "passed" if all(c["status"] == "passed" for c in self.cases) else "failed"
        return {"schema": "pi-qualify.v1", "status": status, "cases": self.cases,
                "pending_trust": self.pending_trust}


def parse(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check-built", action="store_true")
    mode.add_argument("--run", action="store_true")
    ap.add_argument("--built", default=str(BUILT), help="built package directory")
    ap.add_argument("--home", help="scratch HOME for --run")
    ap.add_argument("--workdir", help="scratch work directory for --run")
    ap.add_argument("--plugin", nargs=2, action="append", metavar=("DIR", "NAME"))
    ap.add_argument("--owner-home")
    ap.add_argument("--evidence", metavar="DIR")
    ap.add_argument("--bin", default="pi")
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
                raise Unjudgeable(f"built package directory {built} does not exist")
            problems = check_built(built, bin_path)
            if problems:
                print(f"qualify --check-built: {len(problems)} problem(s):", file=sys.stderr)
                for p in problems:
                    print(f"  {p}", file=sys.stderr)
                return 1
            print(f"qualify --check-built: {built} passed feature rows, manifest/identity, "
                  "roles, resource reachability and isolated Pi RPC observations")
            return 0
        if len(args.plugin) != 1:
            raise Unjudgeable("--run takes exactly one --plugin DIR NAME")
        src, name = args.plugin[0]
        src = Path(src).resolve()
        if not (src / "package.json").is_file() or not (src / "skills").is_dir():
            raise Unjudgeable(f"{src} is not a built Pi package")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
            raise Unjudgeable(f"package name {name!r} is not a package name")
        owner = Path(args.owner_home or Path.home()).resolve()
        home = Path(args.home).resolve()
        if home == owner:
            raise Unjudgeable(f"--home {home} is the invoking user's own HOME")
        if shutil.which(bin_path) is None and not os.access(bin_path, os.X_OK):
            raise Unjudgeable(f"{bin_path} is not an executable pi binary")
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
    return 0 if evidence["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
