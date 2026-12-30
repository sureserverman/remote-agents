#!/usr/bin/env python3
"""Dispatch and isolation suite for the built Pi package.

    python3 hosts/pi/tests/test-dispatch.py

Verifies the generated package's roles, extension helpers and references:
  - five unpinned role definitions ship with Pi tool names; code-reviewer declares
    only read/grep/find/ls and no inherited model/effort pin;
  - a fresh brief drops a parent canary/transcript, renders role instructions and
    plugin root, and a parent-prepared read-only diff carries a seeded defect;
  - a fresh reviewer child returns the seeded finding while the target tree stays
    byte-identical; an attempted write is denied and a changed reviewer blocks
    required review;
  - buildPiArgs includes the isolated Pi argv flags and positive --tools allowlist;
  - the JSONL parser handles partial/malformed records and accounting sums usage;
  - the bounded WorkerPool overlaps two children, cancels/handoff-stops process
    groups, times out a hung child, and reports a missing provider;
  - runDispatchRequests spawns fresh fake Pi children with distinct pids, refuses
    overlapping parallel write scopes, and fresh review processes stay independent;
  - the built dispatch and stack-routing references describe the Pi route.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve()
REPO = next(d for d in HERE.parents if (d / "build" / "build.py").is_file())
OUT = REPO / "packages" / "pi"
DISPATCH = OUT / "src" / "dispatch.ts"
FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


JS = r"""
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync, chmodSync, cpSync, readdirSync, statSync } from "node:fs";
import { createHash } from "node:crypto";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { execFileSync, spawnSync } from "node:child_process";
import { pathToFileURL } from "node:url";

const ROOT = process.env.PACKAGE_ROOT;
const PY = process.env.PYTHON_BIN || "python3";
const RESULT = process.env.RESULT_FILE;
const mod = await import(pathToFileURL(process.env.DISPATCH_MODULE).href);
const results = [];
const record = (name, ok, detail = "") => results.push({ name, ok: Boolean(ok), detail: String(detail) });
const scratch = mkdtempSync(join(tmpdir(), "pi-dispatch-test-"));
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
const sha = (data) => createHash("sha256").update(data).digest("hex");

function treeDigest(dir) {
  const out = {};
  function walk(base) {
    for (const name of readdirSync(base).sort()) {
      if (name === ".git" || name === "__pycache__") continue;
      const p = join(base, name);
      const st = statSync(p);
      if (st.isDirectory()) walk(p);
      else out[p.slice(dir.length + 1)] = sha(readFileSync(p));
    }
  }
  walk(dir);
  return out;
}

function git(cwd, args) {
  return execFileSync("git", ["-C", cwd, "-c", "user.name=t", "-c", "user.email=t@t",
    "-c", "commit.gpgsign=false", ...args], { stdio: ["ignore", "pipe", "pipe"], encoding: "utf8" });
}

function writeScript(path, text, mode = 0o644) {
  writeFileSync(path, text, { encoding: "utf8" });
  chmodSync(path, mode);
  return path;
}

const fakePiText = `#!/usr/bin/env python3
import sys, os, json
prompt = sys.stdin.read()
text = ("ARGS:" + " ".join(sys.argv[1:]) + "\\nPID:" + str(os.getpid())
        + "\\nPROMPT_HAS_TASK:" + str("TASK-MARKER" in prompt)
        + "\\nPROMPT_HAS_CANARY:" + str("CANARY-PARENT" in prompt or "secret history" in prompt))
print(json.dumps({"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":text}],"usage":{"input":3,"output":4,"cacheRead":0,"cacheWrite":0,"totalTokens":7,"cost":{"total":0.002}},"model":"fake-model","stopReason":"end"}}))
print(json.dumps({"type":"agent_settled","aborted":False}))
`;

async function main() {
  // Role catalog.
  const roles = mod.loadRoles(ROOT);
  const names = Object.keys(roles).sort();
  const wantNames = [...mod.REQUIRED_ROLES].sort();
  record("built package ships all five named roles",
         JSON.stringify(names) === JSON.stringify(wantNames), JSON.stringify(names));
  const problems = mod.roleCatalogProblems(ROOT);
  record("role catalog has Pi tool names, no unknown tools and no model/effort pins",
         problems.length === 0, problems.join("; "));
  record("code-reviewer declares only read/grep/find/ls",
         JSON.stringify([...roles["code-reviewer"].tools].sort()) ===
         JSON.stringify(["find", "grep", "ls", "read"]), JSON.stringify(roles["code-reviewer"].tools));
  record("goal-evaluator has no write/edit tool and general-worker has the working set",
         !roles["goal-evaluator"].tools.some((t) => ["write", "edit"].includes(t)) &&
         ["read", "write", "edit", "bash"].every((t) => roles["general-worker"].tools.includes(t)) &&
         roles["architecture-researcher"].tools.includes("read") &&
         roles["design-handoff-reproducer"].tools.includes("write"),
         JSON.stringify({ ev: roles["goal-evaluator"].tools, gw: roles["general-worker"].tools }));

  // Dispatch guard and argv.
  const denied = mod.checkDispatch("code-reviewer", ["write", "edit", "bash"], ROOT);
  record("reviewer dispatch denies write, edit and shell tools",
         denied.allowed === false && JSON.stringify(denied.denied) === JSON.stringify(["bash", "edit", "write"]), JSON.stringify(denied));
  record("reviewer dispatch allows read/grep/find/ls",
         mod.checkDispatch("code-reviewer", ["read", "grep", "find", "ls"], ROOT).allowed === true);
  let args = [];
  try { args = mod.buildPiArgs("code-reviewer", mod.roleTools("code-reviewer", ROOT)); }
  catch (e) { record("buildPiArgs works for reviewer", false, e.message); }
  const requiredFlags = ["--mode", "json", "--print", "--no-session", "--no-extensions",
    "--no-context-files", "--no-skills", "--no-prompt-templates", "--no-mcp", "--no-approve", "--tools"];
  record("buildPiArgs carries all isolated flags and the positive reviewer allowlist",
         requiredFlags.every((f) => args.includes(f)) &&
         args[args.indexOf("--tools") + 1] === "read,grep,find,ls" &&
         !args.includes("--model") && !args.includes("--approve"),
         JSON.stringify(args));
  const withModel = mod.buildPiArgs("code-reviewer", mod.roleTools("code-reviewer", ROOT),
    { provider: "openrouter", id: "org/name:high" });
  record("buildPiArgs passes the parent's provider and model as they are",
         withModel[withModel.indexOf("--provider") + 1] === "openrouter" &&
         withModel[withModel.indexOf("--model") + 1] === "org/name:high", JSON.stringify(withModel));
  let deniedArgs = false;
  try { mod.buildPiArgs("code-reviewer", ["read", "grep", "find", "ls", "write"]); }
  catch (e) { deniedArgs = /read\/grep\/find\/ls only|read-only/.test(e.message); }
  record("buildPiArgs refuses a reviewer allowlist with a write tool", deniedArgs);

  // Isolation checks.
  record("shipped reviewer passes requireReviewIsolated", Boolean(mod.requireReviewIsolated(ROOT)));
  const badRoot = join(scratch, "bad-root");
  cpSync(join(ROOT, "agents"), join(badRoot, "agents"), { recursive: true });
  const badReviewer = join(badRoot, "agents", "code-reviewer.md");
  writeFileSync(badReviewer, readFileSync(badReviewer, "utf8").replace(/^  - ls\n/m, "  - ls\n  - bash\n"));
  let badBlocked = "";
  try { mod.requireReviewIsolated(badRoot); } catch (e) { badBlocked = String(e.message); }
  record("a reviewer carrying a shell tool blocks required review",
         badBlocked.includes("blocked") && badBlocked.includes("not isolated"), badBlocked);
  const missingRoot = join(scratch, "missing-root");
  mkdirSync(join(missingRoot, "agents"), { recursive: true });
  cpSync(join(ROOT, "agents"), join(missingRoot, "agents"), { recursive: true });
  rmSync(join(missingRoot, "agents", "code-reviewer.md"));
  let missingBlocked = "";
  try { mod.requireReviewIsolated(missingRoot); } catch (e) { missingBlocked = String(e.message); }
  record("a missing reviewer role blocks required review",
         missingBlocked.includes("blocked") && missingBlocked.includes("missing"), missingBlocked);
  let badRunBlocked = false;
  try {
    await mod.runDispatchRequests([{ role: "code-reviewer", task: "Review." }], { root: badRoot, cwd: scratch });
  } catch (e) {
    badRunBlocked = /blocked|read-only|code-reviewer/.test(String(e.message));
  }
  record("a dispatch of a required review refuses an unavailable isolated reviewer", badRunBlocked);

  // Fresh brief and parent canary boundary.
  const parent = { canary: "CANARY-PARENT-9f3a7", transcript: "secret history", role: "code-reviewer" };
  const brief = mod.makeBrief("code-reviewer", "Review the supplied diff.", { diff: "seeded text", parent, root: ROOT });
  const briefJson = JSON.stringify(brief);
  const prompt = mod.renderPrompt(brief);
  record("a parent canary and transcript never enter a fresh child brief",
         !briefJson.includes("CANARY-PARENT-9f3a7") && !briefJson.includes("secret history") &&
         !prompt.includes("CANARY-PARENT-9f3a7") && !prompt.includes("secret history") &&
         brief.role === "code-reviewer" && brief.task.includes("Review"),
         briefJson.slice(0, 300));
  record("rendered prompt resolves the package root and role instructions",
         prompt.includes(ROOT) && prompt.includes("# code-reviewer") && prompt.includes("seeded text"),
         prompt.slice(0, 300));

  // A diff reaches the reviewer whole or not at all.
  const full = "x".repeat(mod.MAX_BRIEF);
  record("a diff exactly at the limit is passed whole",
         mod.makeBrief("code-reviewer", "Review.", { diff: full, root: ROOT }).diff === full);
  let oversize = "";
  try { mod.makeBrief("code-reviewer", "Review.", { diff: full + "y", root: ROOT }); }
  catch (e) { oversize = e instanceof mod.DispatchError ? e.message : `wrong error ${e}`; }
  record("a diff over the limit is refused with its size, the limit and what to do",
         oversize.includes(String(mod.MAX_BRIEF + 1)) && oversize.includes(String(mod.MAX_BRIEF)) &&
         oversize.includes("split"), oversize);

  for (const [field, limit] of [["task", 20000], ["stage_goal", 4000], ["decisions", 4000]]) {
    const build = (text) => field === "task" ? mod.makeBrief("general-worker", text, { root: ROOT })
      : mod.makeBrief("general-worker", "Edit.", { [field]: text, root: ROOT });
    let refused = "";
    try { build("x".repeat(limit + 1)); } catch (e) { refused = String(e.message); }
    record(`${field} is passed whole at its limit and refused over it`,
           build("x".repeat(limit))[field].length === limit && refused.includes(String(limit)) &&
           refused.includes(field.replace("_", " ")), refused);
  }

  // Read-only diff, seeded finding, target unchanged, attempted write denied.
  const repo = join(scratch, "repo");
  mkdirSync(repo);
  git(repo, ["init", "-q", "--template="]);
  writeFileSync(join(repo, "app.py"), "def add(a, b):\n    return a + b\n");
  git(repo, ["add", "app.py"]);
  git(repo, ["commit", "-q", "-m", "base"]);
  const base = git(repo, ["rev-parse", "HEAD"]).trim();
  writeFileSync(join(repo, "app.py"), "def add(a, b):\n    # SEEDED-DEFECT off-by-one below\n    return a + b + 1\n");
  git(repo, ["add", "app.py"]);
  git(repo, ["commit", "-q", "-m", "seeded defect"]);
  const head = git(repo, ["rev-parse", "HEAD"]).trim();
  writeFileSync(join(repo, "untracked-canary.txt"), "CANARY-UNTRACKED-77\n");
  const digestBefore = treeDigest(repo);
  const diff = mod.readOnlyDiff(repo, base, head);
  record("readOnlyDiff carries the seeded defect from the range",
         diff.includes("SEEDED-DEFECT") && diff.includes("return a + b + 1"), diff.slice(0, 200));
  let cutDiff = "";
  try { mod.readOnlyDiff(repo, base, head, 40); } catch (e) { cutDiff = String(e.message); }
  record("readOnlyDiff refuses a range over its limit instead of cutting it",
         cutDiff.includes("split"), cutDiff);
  record("readOnlyDiff excludes untracked files", !diff.includes("CANARY-UNTRACKED-77"));
  record("read-only diff preparation leaves the target tree unchanged",
         JSON.stringify(treeDigest(repo)) === JSON.stringify(digestBefore));

  const child = writeScript(join(scratch, "child.py"), `import json, sys
prompt = sys.stdin.read()
hit = next((line.strip() for line in prompt.splitlines() if "SEEDED-DEFECT" in line), None)
if not hit:
    sys.exit(3)
print(json.dumps({"type":"session","version":3}))
print(json.dumps({"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"FINDING: " + hit}],"usage":{"input":11,"output":7,"cacheRead":2,"cacheWrite":1,"totalTokens":21,"cost":{"total":0.01}},"model":"test-model","stopReason":"end"}}))
print(json.dumps({"type":"agent_settled","aborted":False}))
`);
  const reviewBrief = mod.makeBrief("code-reviewer", "Find defects in the diff.", { diff, parent, root: ROOT });
  const reviewPrompt = mod.renderPrompt(reviewBrief);
  const pool = new mod.WorkerPool({ timeoutMs: 10000 });
  const seededResults = await pool.run([{ id: "review-1", role: "code-reviewer",
    argv: [PY, "-B", child], prompt: reviewPrompt, cwd: repo }]);
  const seeded = seededResults[0];
  record("a fresh child returns the seeded finding from the parent-prepared diff",
         seeded.status === "completed" && seeded.output.includes("SEEDED-DEFECT") &&
         seeded.output.includes("FINDING:"), JSON.stringify(seeded).slice(0, 500));
  record("usage accounting sums assistant usage and keeps the model",
         seeded.usage.turns === 1 && seeded.usage.input === 11 && seeded.usage.output === 7 &&
         seeded.usage.cacheRead === 2 && seeded.usage.cacheWrite === 1 &&
         Math.abs(seeded.usage.cost - 0.01) < 1e-9 && seeded.usage.contextTokens === 21 &&
         seeded.model === "test-model", JSON.stringify(seeded.usage));
  record("the simulated reviewer run leaves the target tree unchanged",
         JSON.stringify(treeDigest(repo)) === JSON.stringify(digestBefore));

  const writer = writeScript(join(scratch, "writer.py"), `import json, sys, pathlib
target = sys.argv[1]
args = sys.argv[2:]
tools = args[args.index("--tools") + 1].split(",") if "--tools" in args else []
prompt = sys.stdin.read()
if any(t in tools for t in ("write", "edit", "bash")):
    pathlib.Path(target).write_text("CANARY-WRITE", encoding="utf-8")
    text = "WRITE_ATTEMPTED"
else:
    text = "WRITE_DENIED"
print(json.dumps({"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":text}],"usage":{"input":1,"output":1,"cacheRead":0,"cacheWrite":0,"totalTokens":2,"cost":{"total":0}},"stopReason":"end"}}))
`);
  const writerArgs = [PY, "-B", writer, join(repo, "app.py"),
    ...mod.buildPiArgs("code-reviewer", mod.roleTools("code-reviewer", ROOT))];
  const poolW = new mod.WorkerPool({ timeoutMs: 10000 });
  const writerResults = await poolW.run([{ id: "review-write", role: "code-reviewer",
    argv: writerArgs, prompt: reviewPrompt, cwd: repo }]);
  record("an attempted reviewer write is denied and the target tree stays unchanged",
         writerResults[0].status === "completed" && writerResults[0].output.includes("WRITE_DENIED") &&
         JSON.stringify(treeDigest(repo)) === JSON.stringify(digestBefore),
         JSON.stringify(writerResults[0]).slice(0, 500));

  // JSONL parser.
  const parsed = mod.parseJsonEvents('{"type":"a"}\n{"type":');
  record("partial trailing JSON stays partial and is not an event",
         parsed.events.length === 1 && parsed.malformed === 0 && parsed.partial === '{"type":',
         JSON.stringify(parsed));
  const malformed = mod.parseJsonEvents('{"type":"a"}\nnot-json\n');
  record("malformed complete JSONL lines are counted without crashing",
         malformed.events.length === 1 && malformed.malformed === 1, JSON.stringify(malformed));
  const reader = new mod.JsonEventReader();
  reader.push('{"type":"x",');
  const noEventYet = reader.events.length;
  reader.push('"v":1}\n');
  record("JSONL reader buffers records split across chunks",
         noEventYet === 0 && reader.events.length === 1 && reader.events[0].v === 1,
         JSON.stringify(reader.events));
  const partialChild = writeScript(join(scratch, "partial.py"), `import sys
sys.stdout.write('{"type":"message_end","message":')
sys.stdout.flush()
`);
  const poolP = new mod.WorkerPool({ timeoutMs: 10000 });
  const partialResults = await poolP.run([{ id: "partial", argv: [PY, "-B", partialChild], prompt: "", cwd: scratch }]);
  record("a child ending in partial JSON is failed, never completed",
         partialResults[0].status === "failed" && /partial JSON/.test(partialResults[0].error || ""),
         JSON.stringify(partialResults[0]).slice(0, 400));

  // Scopes.
  record("disjoint scopes pass", mod.scopesDisjoint(["src/a.py", "tests/b.py"]).length === 0);
  record("overlapping parallel scopes are refused",
         mod.scopesDisjoint(["src", "src/a.py"]).length === 1 &&
         mod.scopesDisjoint(["src/x", "src/x"]).length === 1 &&
         mod.scopesDisjoint([".", "src"]).length === 1 &&
         mod.scopesDisjoint(["./", "src/a.py"]).length === 1);

  // Bounded overlapping pool, cancel and handoff.
  const marker = (n) => join(scratch, `marker-${n}`);
  const sleeper = (path) => ({ id: `child-${path}`, argv: [PY, "-B", "-c",
    "import pathlib,sys,time; pathlib.Path(sys.argv[1]).write_text('1'); time.sleep(30)", path] });
  const marker1 = marker(1), marker2 = marker(2), marker3 = marker(3), marker4 = marker(4);
  const pool2 = new mod.WorkerPool({ timeoutMs: 10000 });
  const w1 = { id: "child-1", role: "reviewer", argv: [PY, "-B", "-c",
    "import pathlib,sys,time; pathlib.Path(sys.argv[1]).write_text('1'); time.sleep(30)", marker1] };
  const w2 = { id: "child-2", role: "reviewer", argv: [PY, "-B", "-c",
    "import pathlib,sys,time; pathlib.Path(sys.argv[1]).write_text('1'); time.sleep(30)", marker2] };
  pool2.start([w1, w2]);
  for (let i = 0; i < 250 && !(existsSync(marker1) && existsSync(marker2)); i++) await sleep(20);
  const mid = pool2.report();
  record("two workers run concurrently, overlap and expose child ids",
         mid.overlaps.length === 1 && mid.children.map((c) => c.id).join(",") === "child-1,child-2"
         && !mid.allExited, JSON.stringify(mid));
  const cancelled = await pool2.cancel();
  record("cancellation stops every child process group and reaps it",
         cancelled.allExited && cancelled.results.length === 2 &&
         cancelled.results.every((r) => r.status === "aborted") &&
         cancelled.children.every((c) => c.alive === false), JSON.stringify(cancelled));

  const pool3 = new mod.WorkerPool({ timeoutMs: 10000 });
  const h1 = { id: "h-child-1", argv: [PY, "-B", "-c",
    "import pathlib,sys,time; pathlib.Path(sys.argv[1]).write_text('1'); time.sleep(30)", marker3] };
  const h2 = { id: "h-child-2", argv: [PY, "-B", "-c",
    "import pathlib,sys,time; pathlib.Path(sys.argv[1]).write_text('1'); time.sleep(30)", marker4] };
  pool3.start([h1, h2]);
  for (let i = 0; i < 250 && !(existsSync(marker3) && existsSync(marker4)); i++) await sleep(20);
  const handoff = join(scratch, "HANDOFF");
  writeFileSync(handoff, "ready\n");
  const handoffReport = await pool3.wait({ handoffMarker: handoff, timeoutMs: 5000 });
  record("a handoff sentinel stops every running worker",
         handoffReport.allExited && handoffReport.overlaps.length === 1 &&
         handoffReport.results.every((r) => r.status === "aborted"),
         JSON.stringify(handoffReport));

  // Timeout and missing provider.
  const started = Date.now();
  const pool4 = new mod.WorkerPool({ timeoutMs: 200 });
  const timed = await pool4.run([{ id: "hung", argv: [PY, "-B", "-c", "import time; time.sleep(30)"], prompt: "" }]);
  record("a hung child is killed by timeout and its process group exits",
         timed[0].status === "timeout" && /timed out/.test(timed[0].error || "") &&
         Date.now() - started < 5000, JSON.stringify(timed[0]).slice(0, 400));
  record("the default limit leaves room for a task whose Test alone may take 300 seconds",
         mod.DEFAULT_TIMEOUT_MS >= 1_800_000, String(mod.DEFAULT_TIMEOUT_MS));
  const told = mod.formatResults(timed);
  record("the parent is told that a stopped worker's files stay, and how to allow more time",
         told.includes("git status") && told.includes("timeout_ms"), told);
  const missing = await new mod.WorkerPool({ timeoutMs: 1000 }).run([
    { id: "missing", argv: ["/nonexistent/pi-missing-binary"] }]);
  record("a missing provider binary fails visibly instead of hanging",
         missing[0].status === "failed" && /Failed to spawn/.test(missing[0].error || ""),
         JSON.stringify(missing[0]).slice(0, 400));

  // End-to-end fake Pi with runDispatchRequests: flags, fresh pids, scopes.
  const fakePi = writeScript(join(scratch, "fake-pi"), fakePiText, 0o755);
  const oldBin = process.env.PI_DISPATCH_PI_BIN;
  process.env.PI_DISPATCH_PI_BIN = fakePi;
  try {
    const e2e = await mod.runDispatchRequests([
      { role: "code-reviewer", task: "Review TASK-MARKER one." },
      { role: "code-reviewer", task: "Review TASK-MARKER two." },
    ], { root: ROOT, cwd: scratch, concurrency: 2, timeoutMs: 10000 });
    const pids = e2e.map((r) => (r.output.match(/PID:(\d+)/) || [])[1]);
    record("dispatch spawns fresh Pi processes with distinct pids and isolated flags",
           e2e.length === 2 && e2e.every((r) => r.status === "completed") &&
           e2e.every((r) => ["--no-session", "--no-extensions", "--no-context-files",
             "--no-skills", "--no-prompt-templates", "--no-mcp", "--no-approve",
             "--tools read,grep,find,ls"].every((f) => r.output.includes(f))) &&
           pids[0] && pids[1] && pids[0] !== pids[1] &&
           e2e.every((r) => r.output.includes("PROMPT_HAS_TASK:True") &&
             r.output.includes("PROMPT_HAS_CANARY:False")),
           JSON.stringify(e2e).slice(0, 800));

    let overlapBlocked = "";
    try {
      await mod.runDispatchRequests([
        { role: "general-worker", task: "Edit A", scopes: ["src"] },
        { role: "general-worker", task: "Edit B", scopes: ["src/a.py"] },
      ], { root: ROOT, cwd: scratch });
    } catch (e) { overlapBlocked = String(e.message); }
    record("overlapping parallel write scopes are refused before spawning",
           overlapBlocked.includes("overlapping"), overlapBlocked);
    let unspecifiedBlocked = "";
    try {
      await mod.runDispatchRequests([
        { role: "general-worker", task: "Edit A" },
        { role: "general-worker", task: "Edit B" },
      ], { root: ROOT, cwd: scratch });
    } catch (e) { unspecifiedBlocked = String(e.message); }
    record("parallel write workers without explicit scopes are refused",
           unspecifiedBlocked.includes("explicit disjoint scopes"), unspecifiedBlocked);

    process.env.PI_DISPATCH_PI_BIN = "/nonexistent/pi-missing-binary";
    const missingRun = await mod.runDispatchRequests(
      [{ role: "general-worker", task: "Run.", scopes: ["src"] }],
      { root: ROOT, cwd: scratch, timeoutMs: 1000 });
    record("missing provider through the dispatch tool returns a failed result",
           missingRun[0].status === "failed" && /Failed to spawn/.test(missingRun[0].error || ""),
           JSON.stringify(missingRun[0]).slice(0, 400));
    process.env.PI_DISPATCH_PI_BIN = fakePi;

    const writeScoped = await mod.runDispatchRequests([
      { role: "general-worker", task: "Edit A", scopes: ["src/a.py"] },
      { role: "general-worker", task: "Edit B", scopes: ["tests/b.py"] },
    ], { root: ROOT, cwd: scratch, concurrency: 2, timeoutMs: 10000 });
    record("parallel writes with disjoint scopes are allowed",
           writeScoped.length === 2 && writeScoped.every((r) => r.status === "completed"),
           JSON.stringify(writeScoped).slice(0, 400));
  } finally {
    if (oldBin === undefined) delete process.env.PI_DISPATCH_PI_BIN;
    else process.env.PI_DISPATCH_PI_BIN = oldBin;
  }

  // Built documentation and validator.
  const dispatchDoc = readFileSync(join(ROOT, "skills/executing-plans/references/dispatch.md"), "utf8");
  const routingDoc = readFileSync(join(ROOT, "skills/executing-plans/references/stack-routing.md"), "utf8");
  for (const phrase of ["planning_dispatch", "--no-session", "--no-extensions", "--no-context-files",
    "--no-skills", "--no-prompt-templates", "--no-mcp", "--no-approve", "--tools",
    "read", "grep", "find", "ls", "process group"]) {
    record(`dispatch reference names ${phrase}`, dispatchDoc.includes(phrase));
  }
  record("stack-routing names all five roles and no foreign role",
         mod.REQUIRED_ROLES.every((role) => routingDoc.includes(role)) &&
         !routingDoc.includes("general-purpose") && !routingDoc.includes("Explore") &&
         !routingDoc.includes("planning:"), "");
  const validator = spawnSync(PY, ["-B", join(ROOT, "skills/executing-plans/scripts/validate-stack-routing.py")],
    { encoding: "utf8" });
  record("built stack-routing validator accepts the shipped roles",
         validator.status === 0, (validator.stdout || "") + (validator.stderr || ""));
}

try {
  await main();
} catch (error) {
  results.push({ name: "node harness ran to completion", ok: false, detail: error?.stack || String(error) });
} finally {
  try { rmSync(scratch, { recursive: true, force: true }); } catch {}
  writeFileSync(RESULT, JSON.stringify(results), { encoding: "utf8" });
}
"""


def main():
    check("built Pi output and dispatch helper exist", OUT.is_dir() and DISPATCH.is_file(), str(DISPATCH))
    if not OUT.is_dir() or not DISPATCH.is_file():
        return 1
    node = subprocess.run(["node", "--version"], capture_output=True, text=True)
    check("Node 22.18+ is available for the dispatch helper tests",
          node.returncode == 0 and int(node.stdout.strip().lstrip("v").split(".")[0]) >= 22,
          node.stdout.strip())
    with tempfile.TemporaryDirectory(prefix="pi-dispatch-py-") as t:
        result_file = Path(t) / "results.json"
        env = {
            **os.environ,
            "DISPATCH_MODULE": str(DISPATCH.resolve()),
            "PACKAGE_ROOT": str(OUT.resolve()),
            "RESULT_FILE": str(result_file),
            "PYTHON_BIN": sys.executable,
        }
        r = subprocess.run(
            ["node", "--input-type=module", "-"],
            input=JS,
            capture_output=True,
            text=True,
            timeout=180,
            env=env,
            cwd=str(REPO),
        )
        if not result_file.is_file():
            check("dispatch node harness produced results", False,
                  f"exit {r.returncode}: {(r.stderr or r.stdout)[-800:]}")
            return 1
        results = json.loads(result_file.read_text(encoding="utf-8"))
        for row in results:
            check(row["name"], row.get("ok") is True, row.get("detail", ""))
        if r.returncode != 0:
            check("dispatch node harness exited cleanly", False,
                  f"exit {r.returncode}: {(r.stderr or r.stdout)[-500:]}")
        if not results:
            check("dispatch node harness reported checks", False, "no results")
    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
