#!/usr/bin/env python3
"""Build suite for the Pi host — run directly:
    python3 hosts/pi/tests/test-build.py

Guarantees before the loader tests mean anything:
  - `build.py --host pi --check` matches the committed output, and two independent
    builds are byte-identical;
  - the installed package carries a stamped explicit pi manifest (name, version,
    engines, files, skills, one extension entry), all 11 skill names, the five
    role definitions as unpinned data with translated Pi tool names, and every
    required helper and role the build needs;
  - `tests`, fixtures and excluded foreign hooks/installers are absent;
  - a missing helper, a wrong manifest version, an inherited model/effort pin, a
    missing extension entry and a missing role are caught by the built-output check;
  - `check-agent-pins.py` sweeps Pi's built agents clean;
  - ask_owner's tool behavior is exercised directly: non-interactive persistence,
    0600 mode, select/input answers, cancellation/error refusal and empty question;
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
AGENTS = ("architecture-researcher", "code-reviewer", "design-handoff-reproducer",
          "goal-evaluator", "general-worker")
SKILLS = ("applying-design-handoff", "architecting-projects", "backlog", "brainstorming",
          "decisions", "executing-plans", "honest-gates", "migrating-plans",
          "planning-projects", "project-maturity", "workflow-spec")
REQUIRED_HELPERS = [
    "src/dispatch.ts",
    "src/telemetry.ts",
    "src/continue.ts",
    "src/recovery.ts",
    "src/view.ts",
    "scripts/design-intake.py",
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
    if not isinstance(engines, dict) or engines.get("pi") != "1.11.0":
        problems.append(f"package.json engines must name tested pi 1.11.0, got {engines!r}")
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


def ask_owner_behavior_checks():
    """Exercise the built ask_owner tool in Node with fake extension contexts."""
    node = shutil.which("node")
    pi = shutil.which("pi")
    if not node or not pi:
        print("SKIP  node or pi unavailable — ask_owner behavior not exercised")
        return
    pkg = None
    cur = Path(pi).resolve()
    for d in [cur, *cur.parents]:
        manifest = d / "package.json"
        if manifest.is_file():
            try:
                if json.loads(manifest.read_text(encoding="utf-8")).get("name") == \
                        "@earendil-works/pi-coding-agent":
                    pkg = d
                    break
            except ValueError:
                pass
    typebox = pkg / "node_modules" / "typebox" if pkg else None
    if typebox is None or not typebox.is_dir():
        print("SKIP  installed typebox unavailable — ask_owner behavior not exercised")
        return
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        (tmp / "node_modules").mkdir()
        os.symlink(typebox.resolve(), tmp / "node_modules" / "typebox")
        shutil.copytree(OUT / "src", tmp / "src")
        project = tmp / "project"
        project.mkdir()
        script = r"""
import fs from "node:fs";
import path from "node:path";
import factory from "./src/index.ts";
import * as telemetry from "./src/telemetry.ts";
const commands = {}, tools = {}, handlers = {};
factory({
  on(event, fn) { (handlers[event] ||= []).push(fn); },
  registerCommand(n, d) { commands[n] = d; },
  registerTool(d) { tools[d.name] = d; },
  getAllTools() { return [{ name: "ask_owner" }, { name: "planning_dispatch" }]; },
});
if (!commands["planning-diagnose"] || !tools["ask_owner"] || !tools["planning_dispatch"])
  throw new Error("registration missing");
const out = {};
const project = process.argv[2];
const ask = tools["ask_owner"];
const sessionCtx = { getSessionId: () => "sess-ask" };
out.empty = await ask.execute("1", { question: "  " }, null, null, { hasUI: false, cwd: project });
out.nonInteractive = await ask.execute("2", { question: "Which color?", options: ["red", "blue"] },
  null, null, { hasUI: false, cwd: project, sessionManager: sessionCtx });
const pfile = path.join(project, ".claude", "pending-question.json");
out.persistedFile = JSON.parse(fs.readFileSync(pfile, "utf-8"));
out.persistedMode = fs.statSync(pfile).mode & 0o777;
const beforeStart = (handlers["before_agent_start"] || [])[0];
if (typeof beforeStart === "function") {
  await beforeStart({ messageType: "custom" },
    { cwd: project, sessionManager: sessionCtx });
  out.pendingAfterCustom = fs.existsSync(pfile);
  await beforeStart({ messageType: "user" },
    { cwd: project, sessionManager: { getSessionId: () => "sess-other" } });
  out.pendingAfterOtherUser = fs.existsSync(pfile);
  await beforeStart({ messageType: "user" },
    { cwd: project, sessionManager: sessionCtx });
  out.pendingAfterUser = fs.existsSync(pfile);
} else {
  out.pendingHookMissing = true;
}
const bigQuestion = "Q".repeat(20000) + "\\n" + "é".repeat(1000);
const bigOptions = Array.from({ length: 100 }, (_, i) => `opt-${i}-` + "x".repeat(300));
out.big = await ask.execute("7", { question: bigQuestion, options: bigOptions }, null, null,
  { hasUI: false, cwd: project, sessionManager: sessionCtx });
const bigText = fs.readFileSync(pfile, "utf-8");
const bigDoc = JSON.parse(bigText);
out.bigBytes = Buffer.byteLength(bigText, "utf8");
out.bigQuestion = bigDoc.question;
out.bigSession = bigDoc.session_id;
out.bigStatus = bigDoc.status;
out.bigPending = telemetry.pendingQuestionForSession(project, "sess-ask");
fs.writeFileSync(pfile, "{bad");
out.badClear = telemetry.clearPendingQuestion(project, "sess-ask");
out.badExists = fs.existsSync(pfile);
fs.writeFileSync(pfile, JSON.stringify({ question: "x".repeat(9000), options: [],
  asked_at: new Date().toISOString(), status: "pending", session_id: "sess-ask" }));
out.oversizeClear = telemetry.clearPendingQuestion(project, "sess-ask");
out.oversizeExists = fs.existsSync(pfile);
out.selected = await ask.execute("3", { question: "Which color?", options: ["red", "blue"] },
  null, null, { hasUI: true, ui: { select: async () => "blue", input: async () => "unused" } });
out.cancelled = await ask.execute("4", { question: "Which color?", options: ["red", "blue"] },
  null, null, { hasUI: true, ui: { select: async () => undefined, input: async () => "unused" } });
out.thrown = await ask.execute("5", { question: "Type one" }, null, null,
  { hasUI: true, ui: { input: async () => { throw new Error("boom"); } } });
out.typed = await ask.execute("6", { question: "Type one" }, null, null,
  { hasUI: true, ui: { input: async () => "typed" } });
console.log(JSON.stringify(out));
"""
        r = subprocess.run([node, "--input-type=module", "-", str(project)],
                           input=script, capture_output=True, text=True, timeout=60,
                           cwd=tmp)
        ok_run = r.returncode == 0
        data = {}
        if ok_run:
            try:
                data = json.loads(r.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError):
                ok_run = False
        check("ask_owner loads in Node with fake extension API", ok_run,
              (r.stderr or r.stdout)[-500:])
        if not ok_run:
            return
        d = data
        check("ask_owner rejects an empty question",
              d.get("empty", {}).get("details", {}).get("error") == "empty question")
        ni = d.get("nonInteractive", {}).get("details", {})
        check("ask_owner persists a pending question outside interactive UI",
              ni.get("persisted") is True and ni.get("answered") is False
              and d.get("persistedFile", {}).get("question") == "Which color?"
              and d.get("persistedFile", {}).get("options") == ["red", "blue"]
              and d.get("persistedFile", {}).get("status") == "pending"
              and d.get("persistedFile", {}).get("session_id") == "sess-ask"
              and d.get("persistedMode") == 0o600,
              f"{ni}, file={d.get('persistedFile')}, mode={d.get('persistedMode')}")
        check("pending question clears on a matching owner prompt, not custom or foreign input",
              not d.get("pendingHookMissing")
              and d.get("pendingAfterCustom") is True
              and d.get("pendingAfterOtherUser") is True
              and d.get("pendingAfterUser") is False, repr(d))
        check("ask_owner bounds an oversized pending marker under the read cap",
              d.get("big", {}).get("details", {}).get("persisted") is True
              and 0 < d.get("bigBytes", 0) <= 8192
              and "truncated" in str(d.get("bigQuestion", ""))
              and d.get("bigSession") == "sess-ask"
              and d.get("bigStatus") == "pending"
              and d.get("bigPending") is True,
              repr({k: d.get(k) for k in ("bigBytes", "bigQuestion", "bigSession",
                                          "bigStatus", "bigPending")})[:500])
        check("pending-question clear refuses unparsable or oversized markers",
              d.get("badClear") is False and d.get("badExists") is True
              and d.get("oversizeClear") is False and d.get("oversizeExists") is True,
              repr({k: d.get(k) for k in ("badClear", "badExists",
                                          "oversizeClear", "oversizeExists")}))
        sel = d.get("selected", {})
        check("ask_owner returns an owner-selected answer from select",
              sel.get("details", {}).get("answered") is True
              and sel.get("details", {}).get("answer") == "blue", repr(sel))
        for key, label in (("cancelled", "select cancel"), ("thrown", "input error")):
            cur = d.get(key, {})
            text = " ".join(c.get("text", "") for c in cur.get("content", []))
            check(f"ask_owner refuses {label} as consent",
                  cur.get("details", {}).get("answered") is False
                  and cur.get("details", {}).get("cancelled") is True
                  and "not consent" in text, repr(cur))
        typed = d.get("typed", {})
        check("ask_owner returns a typed answer from input",
              typed.get("details", {}).get("answered") is True
              and typed.get("details", {}).get("answer") == "typed", repr(typed))


def npm_pack_checks():
    npm = shutil.which("npm")
    if not npm:
        print("SKIP  npm unavailable — package packing not measured")
        return
    # npm 11 enables Node's module compile cache and writes node-compile-cache under
    # TMPDIR; keep the runner's per-check TMPDIR clean.
    env = {**os.environ, "NODE_DISABLE_COMPILE_CACHE": "1"}
    r = subprocess.run([npm, "pack", "--dry-run", "--json"], cwd=OUT,
                       capture_output=True, text=True, timeout=60, env=env)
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
                            cwd=OUT, capture_output=True, text=True, timeout=60, env=env)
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
        check("the diagnostic command reports helpers reachable and tools registered",
              "helpers: reachable" in output and "missing:" not in output
              and "ask_owner" in output and "planning_dispatch" in output
              and "tools:" in output,
              output[-600:])


def main():
    r = build(["--check"])
    check("build --host pi --check is green", r.returncode == 0,
          (r.stdout + r.stderr)[-1200:])
    if not OUT.is_dir():
        print("built output is missing; run build.py --host pi")
        return 1

    problems = check_built_output(OUT, VERSION)
    check("built layout: manifest, 11 skills, 5 pinned-free Pi roles, helpers, resources",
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

    ask_owner_behavior_checks()
    npm_pack_checks()

    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
