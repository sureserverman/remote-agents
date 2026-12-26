#!/usr/bin/env python3
"""Build suite for the Pi host — run directly:
    python3 hosts/pi/tests/test-build.py

Guarantees before the loader tests mean anything:
  - `build.py --host pi --check` matches the committed output, and two independent
    builds are byte-identical;
  - the installed package carries a stamped explicit pi manifest (name, version,
    engines, files, skills, one extension entry), all 11 skill names, the three core
    roles as unpinned data with translated Pi tool names, and every helper/reference
    they and the extension name;
  - `tests`, fixtures and excluded foreign hooks/installers are absent;
  - a missing helper, a wrong manifest version, an inherited model/effort pin, a
    missing extension entry and a missing role are caught by the built-output check;
  - `check-agent-pins.py` sweeps Pi's built agents clean;
  - `npm pack --dry-run` lists the publishable files, and a tarball packed to a temp
    directory and extracted elsewhere loads in Pi (when the binary is installed) with
    its diagnostic command and a skill.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import yaml

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve()
REPO = next(d for d in HERE.parents if (d / "build" / "build.py").is_file())
OUT = REPO / "packages" / "pi"
BUILD = REPO / "build" / "build.py"
VERSION = (REPO / "VERSION").read_text(encoding="utf-8").strip()
PI_TOOLS = {"read", "bash", "edit", "write", "grep", "find", "ls"}
AGENTS = ("architecture-researcher", "code-reviewer", "design-handoff-reproducer")
SKILLS = ("applying-design-handoff", "architecting-projects", "backlog", "brainstorming",
          "decisions", "executing-plans", "honest-gates", "migrating-plans",
          "planning-projects", "project-maturity", "workflow-spec")
REQUIRED_HELPERS = [
    "lib/records_home.py", "lib/plan_parser.py", "lib/staleness.py",
    "hooks/plan_continue_classify.py",
    "skills/executing-plans/scripts/plan-state.py",
    "skills/executing-plans/scripts/plan-progress.py",
    "skills/executing-plans/scripts/context-usage.py",
    "skills/executing-plans/scripts/handoff-envelope.py",
    "skills/executing-plans/scripts/run-card.py",
    "references/handoff-protocol.md", "references/review-catalogs.md",
    "references/records-resolver.md",
]
SKILL_CMD = "skill" + ":"
SKILL_EXEC = SKILL_CMD + "executing-plans"
EXCLUDED = [
    "hooks/plan-continue.sh", "hooks/run-card.sh",
    "skills/executing-plans/scripts/statusline-install.py",
    "skills/executing-plans/scripts/statusline-install-grok.py",
    "skills/executing-plans/scripts/statusline-chain.sh",
]
FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


def frontmatter(text):
    if not text.startswith("---\n"):
        return None, text
    end = text.find("\n---", 4)
    if end < 0:
        return None, text
    return yaml.safe_load(text[4:end]), text[end + 4:]


def referenced_resources(text, rel_file):
    base = os.path.dirname(rel_file)
    found = set()
    for m in re.finditer(r"<planning-plugin>/((?:skills|lib|hooks|references)/[A-Za-z0-9_./-]+)",
                         text):
        found.add(os.path.normpath(m.group(1)))
    for m in re.finditer(r"\]\(([^)\s#]+)(?:#[^)]*)?\)", text):
        raw = m.group(1)
        if raw.startswith(("http:", "https:", "mailto:", "#")):
            continue
        if raw.endswith((".py", ".sh", ".md")):
            norm = os.path.normpath(os.path.join(base, raw))
            if not norm.startswith(".."):
                found.add(norm)
    return {r for r in found if r.startswith(("skills/", "lib/", "hooks/", "references/"))}


def check_built_output(out, version):
    problems = []
    manifest_path = out / "package.json"
    if not manifest_path.is_file():
        return [f"missing package.json in {out}"]
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except ValueError as e:
        return [f"package.json is not JSON: {e}"]
    if manifest.get("name") != "pi-staged-planning":
        problems.append(f"package.json name is {manifest.get('name')!r}, want 'pi-staged-planning'")
    if manifest.get("version") != version:
        problems.append(f"package.json version is {manifest.get('version')!r}, want {version!r}")
    if "pi-package" not in (manifest.get("keywords") or []):
        problems.append("package.json keywords lack pi-package")
    engines = manifest.get("engines") or {}
    if not isinstance(engines, dict) or not str(engines.get("pi", "")).startswith(">=1.11.0"):
        problems.append(f"package.json engines must support pi >=1.11.0, got {engines!r}")
    pi_manifest = manifest.get("pi") or {}
    if pi_manifest.get("extensions") != ["./src/index.ts"]:
        problems.append(f"pi.extensions is {pi_manifest.get('extensions')!r}, want ['./src/index.ts']")
    if pi_manifest.get("skills") != ["./skills"]:
        problems.append(f"pi.skills is {pi_manifest.get('skills')!r}, want ['./skills']")
    files = manifest.get("files") or []
    for needed in ("src/", "skills/", "agents/", "hooks/", "lib/", "references/",
                   "README.md", "LICENSE", "agent-plugin.json"):
        if needed not in files:
            problems.append(f"package.json files lacks {needed}")
    peers = manifest.get("peerDependencies") or {}
    for pkg in ("@earendil-works/pi-coding-agent", "typebox"):
        if peers.get(pkg) != "*":
            problems.append(f"package.json peerDependencies lacks {pkg}: *")
    if manifest.get("dependencies"):
        problems.append("package.json must not carry third-party dependencies")

    ident_path = out / "agent-plugin.json"
    if not ident_path.is_file():
        problems.append("missing agent-plugin.json (declared local identity)")
    else:
        try:
            declared = json.loads(ident_path.read_text(encoding="utf-8")).get("id")
            if declared != "planning@staged-planning":
                problems.append(f"agent-plugin.json declares {declared!r}, want planning@staged-planning")
        except ValueError:
            problems.append("agent-plugin.json is not JSON")

    entry = out / "src" / "index.ts"
    if not entry.is_file():
        problems.append("missing extension entry src/index.ts")
    else:
        src = entry.read_text(encoding="utf-8")
        for needle in ("import.meta.url", "packageRoot", "registerCommand",
                       "planning-diagnose", "incompatible Pi extension API"):
            if needle not in src:
                problems.append(f"src/index.ts lacks {needle!r}")

    skills = sorted(p.parent.name for p in (out / "skills").glob("*/SKILL.md"))
    if skills != sorted(SKILLS):
        problems.append(f"built skills are {skills}, want {sorted(SKILLS)}")

    for name in AGENTS:
        p = out / "agents" / f"{name}.md"
        if not p.is_file():
            problems.append(f"missing role {name}")
            continue
        fm, _ = frontmatter(p.read_text(encoding="utf-8"))
        if not isinstance(fm, dict):
            problems.append(f"{name}: no YAML frontmatter")
            continue
        if fm.get("name") != name:
            problems.append(f"{name}: frontmatter name is {fm.get('name')!r}")
        tools = fm.get("tools")
        if not isinstance(tools, list) or not tools:
            problems.append(f"{name}: tools is not a non-empty list: {tools!r}")
        elif any(t not in PI_TOOLS for t in tools):
            problems.append(f"{name}: unknown Pi tools {sorted(set(tools) - PI_TOOLS)}")
        if name == "code-reviewer" and tools is not None \
                and set(tools) != {"read", "grep", "find", "ls"}:
            problems.append(f"code-reviewer tools are {tools!r}, want read/grep/find/ls only")
        for key in ("model", "effort"):
            if key in fm:
                problems.append(f"{name}: carries an inherited {key} pin ({fm[key]!r})")
        for key in ("subagent", "mainAgent", "excludeDefaultComponents"):
            if key in fm:
                problems.append(f"{name}: carries Antigravity-only field {key}")

    for rel in REQUIRED_HELPERS:
        if not (out / rel).is_file():
            problems.append(f"missing required helper {rel}")
    for rel in EXCLUDED:
        if (out / rel).exists():
            problems.append(f"built output carries excluded {rel}")
    for p in out.rglob("*"):
        rel = p.relative_to(out).as_posix()
        if any(seg in ("__pycache__",) for seg in rel.split("/")):
            continue
        if p.is_dir() and any(seg in ("tests", "fixtures", "test-fixtures")
                              for seg in rel.split("/")):
            problems.append(f"built output carries test path {rel}")
        if p.is_file() and p.suffix in (".pyc", ".pyo"):
            problems.append(f"built output carries {rel}")

    return problems


def build(args, root=None, cwd=None):
    cmd = [sys.executable, "-B", str(BUILD), "--host", "pi"]
    if root:
        cmd += ["--root", str(root)]
    return subprocess.run(cmd + args, cwd=cwd or REPO, capture_output=True, text=True)


def npm_pack_checks():
    npm = shutil.which("npm")
    if not npm:
        print("SKIP  npm unavailable — package packing not measured")
        return
    r = subprocess.run([npm, "pack", "--dry-run", "--json"], cwd=OUT,
                       capture_output=True, text=True, timeout=60)
    listing = []
    if r.returncode == 0:
        try:
            doc = json.loads(r.stdout)
            listing = [f.get("path") for f in doc[0].get("files", [])]
        except (ValueError, IndexError, KeyError):
            listing = []
    check("npm pack --dry-run succeeds and lists the package files",
          r.returncode == 0 and listing, (r.stderr or r.stdout)[-500:])
    for needed in ("package.json", "src/index.ts", "skills/executing-plans/SKILL.md",
                   "agents/code-reviewer.md", "hooks/plan_continue_classify.py",
                   "references/handoff-protocol.md", "README.md", "LICENSE"):
        check(f"npm pack includes {needed}", needed in listing,
              f"{needed} not in {listing[:10]}...")
    for bad in ("hooks/plan-continue.sh", "skills/executing-plans/scripts/statusline-install.py"):
        check(f"npm pack excludes {bad}", bad not in listing)

    with tempfile.TemporaryDirectory() as t:
        dest = Path(t) / "packed"
        dest.mkdir()
        pr = subprocess.run([npm, "pack", "--pack-destination", str(dest), "--json"],
                            cwd=OUT, capture_output=True, text=True, timeout=60)
        if pr.returncode != 0:
            check("npm pack writes a tarball", False, (pr.stderr or pr.stdout)[-500:])
            return
        try:
            name = json.loads(pr.stdout)[0]["filename"]
        except (ValueError, IndexError, KeyError):
            check("npm pack reports its tarball", False, pr.stdout[-300:])
            return
        tarball = dest / name
        check("npm pack wrote a tarball without publishing", tarball.is_file(), str(tarball))
        extracted = Path(t) / "relocated"
        with tarfile.open(tarball) as tf:
            tf.extractall(extracted)
        pkg = extracted / "package"
        check("relocated tarball carries the installed layout",
              (pkg / "package.json").is_file() and (pkg / "src" / "index.ts").is_file()
              and (pkg / "skills" / "executing-plans" / "SKILL.md").is_file()
              and (pkg / "agents" / "code-reviewer.md").is_file()
              and (pkg / "hooks" / "plan_continue_classify.py").is_file())

        pi = shutil.which("pi")
        if not pi:
            print("SKIP  pi unavailable — relocated tarball load not exercised")
            return
        home = Path(t) / "home"
        (home / "tmp").mkdir(parents=True)
        agent = Path(t) / "agent"
        agent.mkdir()
        project = Path(t) / "project"
        project.mkdir()
        (agent / "settings.json").write_text(json.dumps({
            "defaultProjectTrust": "never", "packages": [str(pkg)]}), encoding="utf-8")
        env = {"HOME": str(home), "PI_CODING_AGENT_DIR": str(agent),
               "TMPDIR": str(home / "tmp"), "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
               "TERM": "dumb", "PI_OFFLINE": "1",
               "LANG": os.environ.get("LANG", "C.UTF-8")}
        commands = "\n".join(json.dumps(c) for c in (
            {"id": "c1", "type": "get_commands"},
            {"id": "p1", "type": "prompt", "message": "/planning-diagnose"},
        )) + "\n"
        lr = subprocess.run([pi, "--offline", "--no-mcp", "--mode", "rpc", "--no-session"],
                            cwd=project, env=env, input=commands, capture_output=True,
                            text=True, timeout=60)
        records = []
        for line in lr.stdout.splitlines():
            try:
                records.append(json.loads(line))
            except ValueError:
                pass
        commands_seen = []
        for rec in records:
            if rec.get("type") == "response" and rec.get("id") == "c1" \
                    and rec.get("success") and isinstance(rec.get("data"), dict):
                commands_seen = [c.get("name") for c in rec["data"].get("commands", [])]
        check("relocated tarball loads in Pi with its diagnostic command and a skill",
              lr.returncode == 0 and "planning-diagnose" in commands_seen
              and SKILL_EXEC in commands_seen,
              f"exit {lr.returncode}, commands {commands_seen[:8]}: "
              f"{(lr.stderr or lr.stdout)[-400:]}")
        output = "\n".join(json.dumps(rec) for rec in records)
        check("the diagnostic command reports helpers reachable",
              "helpers: reachable" in output and "missing:" not in output,
              output[-600:])


def main():
    r = build(["--check"])
    check("build --host pi --check is green", r.returncode == 0,
          (r.stdout + r.stderr)[-1200:])
    if not OUT.is_dir():
        print("built output is missing; run build.py --host pi")
        return 1

    problems = check_built_output(OUT, VERSION)
    check("built layout: manifest, 11 skills, 3 pinned-free Pi roles, helpers, resources",
          not problems, "; ".join(problems[:8]))

    with tempfile.TemporaryDirectory() as t:
        dirs = [Path(t) / "a", Path(t) / "b"]
        ok, detail = True, ""
        for d in dirs:
            d.mkdir()
            b = build(["--out", str(d), "--no-lock-check"])
            if b.returncode != 0:
                ok, detail = False, (b.stdout + b.stderr)[-500:]
        if ok:
            def digest(root):
                return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in root.rglob("*") if p.is_file()}
            ok = digest(dirs[0]) == digest(dirs[1])
            detail = f"{len(digest(dirs[0]))} vs {len(digest(dirs[1]))} files"
        check("two independent builds agree byte for byte", ok, detail)

    with tempfile.TemporaryDirectory() as t:
        bad = Path(t) / "out"
        shutil.copytree(OUT, bad)
        (bad / "skills" / "executing-plans" / "scripts" / "plan-state.py").unlink()
        found = check_built_output(bad, VERSION)
        check("a missing referenced helper fails the built-output check",
              any("plan-state.py" in x for x in found), repr(found[:3]))

        shutil.rmtree(bad)
        shutil.copytree(OUT, bad)
        m = json.loads((bad / "package.json").read_text())
        m["version"] = "0.0.0"
        (bad / "package.json").write_text(json.dumps(m))
        found = check_built_output(bad, VERSION)
        check("a wrong manifest version fails the built-output check",
              any("version" in x for x in found), repr(found[:3]))

        shutil.rmtree(bad)
        shutil.copytree(OUT, bad)
        ag = bad / "agents" / "code-reviewer.md"
        text = ag.read_text()
        fm_end = text.find("\n---", 4)
        ag.write_text(text[:fm_end] + "\nmodel: sonnet" + text[fm_end:])
        found = check_built_output(bad, VERSION)
        check("an inherited model pin fails the built-output check",
              any("inherited model pin" in x for x in found), repr(found[:3]))

        shutil.rmtree(bad)
        shutil.copytree(OUT, bad)
        (bad / "src" / "index.ts").unlink()
        found = check_built_output(bad, VERSION)
        check("a missing extension entry fails the built-output check",
              any("src/index.ts" in x for x in found), repr(found[:3]))

        shutil.rmtree(bad)
        shutil.copytree(OUT, bad)
        (bad / "agents" / "design-handoff-reproducer.md").unlink()
        found = check_built_output(bad, VERSION)
        check("a missing role fails the built-output check",
              any("design-handoff-reproducer" in x for x in found), repr(found[:3]))

    r = subprocess.run([sys.executable, "-B", str(REPO / "scripts" / "check-agent-pins.py")],
                       capture_output=True, text=True)
    check("check-agent-pins sweeps the built Pi agents clean", r.returncode == 0,
          (r.stdout + r.stderr)[-800:])
    check("check-agent-pins names the Pi build in its population",
          "Pi" in r.stdout, r.stdout[:300])

    npm_pack_checks()

    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
