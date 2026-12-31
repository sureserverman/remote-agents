#!/usr/bin/env python3
"""Context-usage suite for the Pi host.

    python3 hosts/pi/tests/test-usage.py

Checks the built extension telemetry helpers and the context-usage.py override:
  - below, at and above both policy boundaries (handoff 80% and fit 90%; also the
    first-stage ceiling 80% and sub-plan floor 25%) agree with core verdict precedence
    and exactly match core's verdict/reason output;
  - ctx.getContextUsage() capture records active session, branch, provider/model,
    effective compaction settings (ordinary values, per-model reserveTokens overrides,
    disabled compaction) and observed compaction thresholds; actual vs estimated vs
    null usage and null immediately after compaction are distinguished;
  - model/session switches and invalid samples invalidate the store; stale, foreign,
    disabled, wrong-model, null, malformed and symlinked/FIFO/oversized inputs never
    invent a measurement;
  - a session is bound to the run only by a successful plan-state.py transition
    observed in that session's bash tool result (not repository proximity), and a
    successor supersedes the predecessor binding;
  - the override preserves --limit / limit_source, current-stage projection, join
    precedence, close-out priority and explicit supervisor rollover rules.
"""
import copy
import datetime
import importlib.util
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve()
REPO = next(d for d in HERE.parents if (d / "build" / "build.py").is_file())
OUT = REPO / "packages" / "pi"
TELEMETRY = OUT / "src" / "telemetry.ts"
FIXTURE = HERE.parent / "fixtures" / "pi-1.11.0-session.json"
CU = OUT / "skills" / "executing-plans" / "scripts" / "context-usage.py"
CORE_CU = REPO / "core" / "skills" / "executing-plans" / "scripts" / "context-usage.py"
FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def git(repo, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


def iso(offset_minutes=0):
    t = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=offset_minutes)
    return t.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def make_repo(root, run_id="run-1", revision=3, branch="run", bind=True,
              session="sess-1", model="provider/model", provider="provider",
              model_id="model", head=True):
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--template=", "-b", branch, str(root)], check=True)
    if head:
        git(root, "commit", "-q", "--allow-empty", "-m", "base")
        head_sha = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                                  capture_output=True, text=True, check=True).stdout.strip()
    else:
        head_sha = ""
    (root / "plan.md").write_text(
        "# Project Plan: Test\n\n## Stage 1: One\n- **Scope:** `a.py`\n\n"
        "## Stage 2: Two\n- **Scope:** `a.py`\n")
    stamp = iso()
    state = {
        "schema_version": 2, "run_id": run_id, "revision": revision,
        "phase": "task", "stage": 1, "task": "1.1", "task_desc": "One",
        "plan": str(root / "plan.md"),
        "owner": {"root": str(root.resolve()), "branch": branch,
                  "common": str(root / ".git"), "git_dir": str(root / ".git")},
        "receipts": {"op1": {"request": "x", "receipt": {
            "operation": "transition", "operation_id": "op1", "revision": revision,
            "run_id": run_id, "status": "ok"}}},
        "disposition": "working", "updated": stamp,
    }
    (root / ".claude").mkdir()
    (root / ".claude" / "plan-progress.json").write_text(json.dumps(state))
    if bind:
        write_binding(root, session=session, run_id=run_id, revision=revision,
                      branch=branch, model=model)
    return {"state": state, "head": head_sha}


def write_binding(root, sessions=None, session="sess-1", run_id="run-1",
                  revision=3, branch="run", model="provider/model", updated=None):
    if sessions is None:
        sessions = [session]
    stamp = updated or iso()
    doc = {
        "schema": "pi-session-bindings.v1",
        "bindings": {
            sid: {
                "session_id": sid, "run_id": run_id, "revision": revision,
                "project_root": str(root.resolve()), "branch": branch,
                "model": model, "updated": stamp,
            }
            for sid in sessions
        },
    }
    (root / ".claude" / "plan-session-bindings.json").write_text(json.dumps(doc))


def entry(repo, session="sess-1", tokens=500, window=1000, model="provider/model",
          run_id="run-1", revision=3, branch="run", source="actual", limit=None,
          updated=None, changed=None, **extra):
    stamp = updated or iso()
    e = {
        "session_id": session, "root_session_id": session,
        "enabled": True, "tokens": tokens, "window": window,
        "limit": limit, "model": model, "usage_source": source,
        "run_id": run_id, "revision": revision,
        "project_root": str(repo.resolve()), "branch": branch,
        "updated": stamp, "changed": changed or stamp,
        "percent": (round(tokens * 100 / window, 1)
                    if isinstance(tokens, (int, float)) and window else None),
    }
    e.update(extra)
    return e


def store(repo, sessions, active=None, disabled=False, project_root=None):
    doc = {
        "schema": "pi-plan-context.v1",
        "project_root": str((project_root or repo).resolve()),
        "active_session": active if active is not None else next(iter(sessions), None),
        "sessions": sessions,
    }
    if disabled:
        doc["disabled"] = True
    return doc


def write_store(repo, doc):
    (repo / ".claude" / "plan-context.json").write_text(json.dumps(doc))


def read_store(repo):
    return json.loads((repo / ".claude" / "plan-context.json").read_text())


def cu(repo, *args, env=None):
    e = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    for k in ("PI_MODEL", "PI_PROVIDER", "PI_PROVIDER_MODEL", "PI_PLAN_SESSION_ID", "PI_SESSION_ID",
              "PLANNING_SUPERVISOR_ID_CMD"):
        e.pop(k, None)
    e.update(env or {})
    r = subprocess.run([sys.executable, "-B", str(CU), "--format", "json", *args],
                       cwd=repo, capture_output=True, text=True, env=e, timeout=30)
    try:
        doc = json.loads(r.stdout) if r.stdout.strip() else {}
    except ValueError:
        doc = {}
    return r.returncode, doc, r.stderr


JS = r"""
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync, statSync, symlinkSync, renameSync, chmodSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { execFileSync, spawnSync } from "node:child_process";
import { pathToFileURL } from "node:url";

const ROOT = process.env.PACKAGE_ROOT;
const RESULT = process.env.RESULT_FILE;
const mod = await import(pathToFileURL(process.env.TELEMETRY_MODULE).href);
const results = [];
const record = (name, ok, detail = "") => results.push({ name, ok: Boolean(ok), detail: String(detail) });
const scratch = mkdtempSync(join(tmpdir(), "pi-usage-test-"));

function git(cwd, args) {
  return execFileSync("git", ["-C", cwd, "-c", "user.name=t", "-c", "user.email=t@t",
    "-c", "commit.gpgsign=false", ...args], { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
}
function makeRepo(name, revision = 3, branch = "run") {
  const repo = join(scratch, name);
  mkdirSync(repo);
  git(repo, ["init", "-q", "--template=", "-b", branch]);
  git(repo, ["commit", "-q", "--allow-empty", "-m", "base"]);
  const head = git(repo, ["rev-parse", "HEAD"]).trim();
  mkdirSync(join(repo, ".claude"));
  const ownerRoot = resolve(repo);
  const state = {
    schema_version: 2, run_id: "run-1", revision, phase: "task", stage: 1,
    task: "1.1", task_desc: "One", plan: join(repo, "plan.md"),
    owner: { root: ownerRoot, branch, common: join(repo, ".git"), git_dir: join(repo, ".git") },
    receipts: { op1: { request: "x", receipt: {
      operation: "transition", operation_id: "op1", revision, run_id: "run-1", status: "ok" } } },
    disposition: "working", updated: new Date().toISOString(),
  };
  writeFileSync(join(repo, ".claude", "plan-progress.json"), JSON.stringify(state));
  return { repo, head, ownerRoot };
}
const settings = (extra = {}) => ({ compaction: { reserveTokens: 200, keepRecentTokens: 100, ...extra } });
const readStore = (repo) => JSON.parse(readFileSync(join(repo, ".claude", "plan-context.json"), "utf8"));
const assistant = (totalTokens) => ({ type: "message", message: {
  role: "assistant", stopReason: "end",
  usage: { input: totalTokens, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens } } });

async function main() {
  // 1. Effective compaction settings.
  let c = mod.resolveCompaction({}, { provider: "p", id: "m" });
  record("compaction defaults: enabled, reserveTokens 16384, keepRecentTokens 20000",
         c.ok && c.enabled === true && c.reserveTokens === 16384 && c.keepRecentTokens === 20000,
         JSON.stringify(c));
  c = mod.resolveCompaction({ compaction: { reserveTokens: 2000, keepRecentTokens: 500 } },
                            { provider: "p", id: "m" });
  record("ordinary compaction settings resolve",
         c.ok && c.reserveTokens === 2000 && c.keepRecentTokens === 500, JSON.stringify(c));
  c = mod.resolveCompaction({ compaction: { reserveTokens: 2000, keepRecentTokens: 500,
    modelOverrides: { "p/m": { reserveTokens: 500 } } } }, { provider: "p", id: "m" });
  record("model-specific reserveTokens override wins and other fields fall to ordinary",
         c.ok && c.reserveTokens === 500 && c.keepRecentTokens === 500, JSON.stringify(c));
  c = mod.resolveCompaction({ compaction: { modelOverrides: { "p/m": { reserveTokens: 500 } } } },
                            { provider: "p", id: "m" });
  record("a model override without an ordinary setting falls to the default",
         c.ok && c.reserveTokens === 500 && c.keepRecentTokens === 20000, JSON.stringify(c));
  c = mod.resolveCompaction({ compaction: { enabled: false, reserveTokens: 2000 } },
                            { provider: "p", id: "m" });
  record("disabled compaction resolves explicitly",
         c.ok && c.enabled === false && c.reserveTokens === 2000, JSON.stringify(c));
  for (const [label, bad] of [
    ["negative reserve", { compaction: { reserveTokens: -1 } }],
    ["float reserve", { compaction: { reserveTokens: 1.5 } }],
    ["string reserve", { compaction: { reserveTokens: "10" } }],
    ["invalid modelOverrides", { compaction: { modelOverrides: [] } }],
    ["invalid override entry", { compaction: { modelOverrides: { "p/m": [] } } }],
  ]) {
    const r = mod.resolveCompaction(bad, { provider: "p", id: "m" });
    record(`invalid compaction setting is refused: ${label}`, r.ok === false, JSON.stringify(r));
  }

  // 2. Actual vs estimated vs null usage source.
  const branch = [assistant(500), assistant(800)];
  record("usage equal to the latest assistant usage is actual",
         mod.classifyUsageSource(branch, { tokens: 800 }) === "actual");
  record("usage beyond the latest assistant usage is estimated",
         mod.classifyUsageSource(branch, { tokens: 850 }) === "estimated");
  record("null tokens classify as null",
         mod.classifyUsageSource(branch, { tokens: null }) === "null");
  const compactedBranch = [assistant(500), { type: "compaction", tokensBefore: 600 },
                           { type: "message", message: { role: "user", content: "hi" } }];
  record("pre-compaction assistant usage is not treated as actual after compaction",
         mod.classifyUsageSource(compactedBranch, { tokens: 500 }) === "estimated");
  record("null immediately after compaction classifies as null",
         mod.classifyUsageSource(compactedBranch, { tokens: null }) === "null");

  // 3. Capture writes a bounded private atomic sample with all fields.
  const { repo, head } = makeRepo("capture");
  let cap = mod.captureSample({ sessionId: "sess-1", cwd: repo, provider: "p", modelId: "m",
    modelContextWindow: 1000, usage: { tokens: 500, contextWindow: 1000, percent: 50 },
    settings: settings(), branchEntries: [assistant(500)], now: new Date() });
  record("captureSample writes a fresh sample", cap.written === true && cap.entry?.tokens === 500,
         JSON.stringify(cap).slice(0, 300));
  const storePath = join(repo, ".claude", "plan-context.json");
  const mode = statSync(storePath).mode & 0o777;
  record("telemetry sample is private (0600)", mode === 0o600, mode.toString(8));
  record("capture leaves no temporary file", !existsSync(join(repo, ".claude", ".plan-context.json.tmp")));
  const s1 = JSON.parse(readFileSync(storePath, "utf8"));
  const e1 = s1.sessions["sess-1"];
  record("sample records session, run, revision, branch, provider/model and window",
         s1.schema === "pi-plan-context.v1" && s1.active_session === "sess-1" &&
         e1.session_id === "sess-1" && e1.run_id === "run-1" && e1.revision === 3 &&
         e1.branch === "run" && e1.model === "p/m" && e1.provider === "p" &&
         e1.model_id === "m" && e1.window === 1000 && e1.usage_source === "actual" &&
         e1.limit === 800 && e1.reserve_tokens === 200 && e1.keep_recent_tokens === 100 &&
         e1.compaction_enabled === true && e1.enabled === true, JSON.stringify(e1));
  record("capture records the run state head for stage accounting", e1.head === head, e1.head);

  cap = mod.captureSample({ sessionId: "sess-1", cwd: repo, provider: "p", modelId: "m",
    modelContextWindow: 1000, usage: { tokens: 500, contextWindow: 1000, percent: 50 },
    settings: settings({ modelOverrides: { "p/m": { reserveTokens: 120 } } }),
    branchEntries: [assistant(500)] });
  const e2 = readStore(repo).sessions["sess-1"];
  record("model-specific reserveTokens changes the effective captured limit",
         cap.written === true && e2.limit === 880 && e2.reserve_tokens === 120, JSON.stringify(e2));

  cap = mod.captureSample({ sessionId: "sess-1", cwd: repo, provider: "p", modelId: "m",
    modelContextWindow: 1000, usage: { tokens: 500, contextWindow: 1000, percent: 50 },
    settings: settings({ enabled: false }), branchEntries: [assistant(500)] });
  const e3 = readStore(repo).sessions["sess-1"];
  record("disabled compaction records compaction_enabled false and no sample limit",
         cap.written === true && e3.compaction_enabled === false && e3.limit === null &&
         e3.tokens === 500, JSON.stringify(e3));

  cap = mod.captureSample({ sessionId: "sess-1", cwd: repo, provider: "p", modelId: "m",
    modelContextWindow: 1000, usage: { tokens: null, contextWindow: 1000, percent: null },
    settings: settings(), branchEntries: [assistant(500)] });
  const e4 = readStore(repo).sessions["sess-1"];
  record("null context usage is recorded as null/unknown, never as zero",
         cap.written === true && e4.tokens === null && e4.usage_source === "null" &&
         e4.enabled === false && Boolean(e4.error), JSON.stringify(e4));

  // 4. Observed compaction threshold comparison and null immediately after compaction.
  const { repo: repo2 } = makeRepo("compact");
  mod.captureSample({ sessionId: "sess-c", cwd: repo2, provider: "p", modelId: "m",
    modelContextWindow: 1000, usage: { tokens: 700, contextWindow: 1000, percent: 70 },
    settings: settings(), branchEntries: [assistant(700)] });
  let obs = mod.observeCompaction({ cwd: repo2, sessionId: "sess-c", provider: "p",
    modelId: "m", window: 1000, settings: settings(), tokensBefore: 820,
    reason: "threshold" });
  const ec = readStore(repo2).sessions["sess-c"];
  record("observed compaction threshold compares with window - reserveTokens",
         obs.written === true && obs.expected === 800 && obs.delta === 20 && obs.agrees === true &&
         ec.tokens === null && ec.usage_source === "null" &&
         ec.observed_threshold === 820 && ec.threshold_expected === 800 &&
         ec.threshold_delta === 20 && ec.threshold_agrees === true,
         JSON.stringify({ obs, ec }));
  obs = mod.observeCompaction({ cwd: repo2, sessionId: "sess-c", provider: "p",
    modelId: "m", window: 1000, settings: settings(), tokensBefore: 900,
    reason: "manual" });
  record("a manual compaction records its observation without claiming automatic agreement",
         obs.expected === 800 && obs.delta === 100 && obs.agrees === null, JSON.stringify(obs));
  cap = mod.captureSample({ sessionId: "sess-c", cwd: repo2, provider: "p", modelId: "m",
    modelContextWindow: 1000, usage: { tokens: null, contextWindow: 1000, percent: null },
    settings: settings(), branchEntries: [] });
  record("post-compaction capture stays null/unknown", readStore(repo2).sessions["sess-c"].tokens === null);

  // 5. Invalidation on model and session switches.
  mod.captureSample({ sessionId: "sess-1", cwd: repo, provider: "p", modelId: "m",
    modelContextWindow: 1000, usage: { tokens: 500, contextWindow: 1000, percent: 50 },
    settings: settings(), branchEntries: [assistant(500)] });
  mod.invalidateSession({ cwd: repo, sessionId: "sess-1", reason: "model switched" });
  let inv = readStore(repo).sessions["sess-1"];
  record("model switch invalidates the session sample",
         inv.disabled === true && inv.tokens === null && inv.usage_source === "null" &&
         inv.disabled_reason === "model switched", JSON.stringify(inv));
  mod.captureSample({ sessionId: "sess-1", cwd: repo, provider: "p", modelId: "m",
    modelContextWindow: 1000, usage: { tokens: 500, contextWindow: 1000, percent: 50 },
    settings: settings(), branchEntries: [assistant(500)] });
  await Promise.resolve(mod.switchSession({ cwd: repo, sessionId: "sess-2", reason: "session switched" }));
  let sw = readStore(repo);
  record("session switch activates the new session and invalidates the predecessor sample",
         sw.active_session === "sess-2" && sw.sessions["sess-1"].disabled === true &&
         sw.sessions["sess-2"] === undefined, JSON.stringify(sw));

  // 6. Transition command parser and observed binding.
  const cmdOk = (repoPath) => `python3 plan-state.py transition --repo ${repoPath} --expected-revision 2 --operation-id op2`;
  const { repo: repo3, head: head3 } = makeRepo("bind");
  // Update state to revision 3 with receipt op2 expected 2.
  const stPath = join(repo3, ".claude", "plan-progress.json");
  const st = JSON.parse(readFileSync(stPath, "utf8"));
  st.revision = 3;
  st.receipts = { op2: { request: "x", receipt: { operation: "transition", operation_id: "op2",
    revision: 3, run_id: "run-1", status: "ok" } } };
  writeFileSync(stPath, JSON.stringify(st));
  const validCmd = cmdOk(repo3);
  record("transition parser accepts a real plan-state.py transition",
         mod.parseTransitionCommand(validCmd)?.op_id === "op2");
  record("transition parser accepts a stdin heredoc",
         mod.parseTransitionCommand(validCmd + " <<'EOF'\n{\"phase\": \"task\"}\nEOF")?.op_id === "op2");
  record("transition parser accepts python -B and --repo=value",
         mod.parseTransitionCommand(`python3 -B plan-state.py transition --repo=${repo3} --expected-revision 2 --operation-id op2`)?.op_id === "op2");
  record("transition parser accepts env/backslash-newline",
         mod.parseTransitionCommand(`FOO=1 \\\npython3 plan-state.py transition --repo ${repo3} --expected-revision 2 --operation-id op2`)?.op_id === "op2");
  for (const [label, bad] of [
    ["grep mention", "grep plan-state.py transition docs/plan.md"],
    ["echo mention", `echo python3 plan-state.py transition --repo ${repo3} --expected-revision 2 --operation-id op2`],
    ["heredoc body text", `cat <<'EOF'\npython3 plan-state.py transition --repo ${repo3} --expected-revision 2 --operation-id op2\nEOF`],
    ["python -c", `python3 -c pass plan-state.py transition --repo ${repo3} --expected-revision 2 --operation-id op2`],
    ["python -m", `python3 -m json plan-state.py transition --repo ${repo3} --expected-revision 2 --operation-id op2`],
    ["python --version", `python3 --version plan-state.py transition --repo ${repo3} --expected-revision 2 --operation-id op2`],
    ["extra argument", `python3 plan-state.py transition --repo ${repo3} --expected-revision 2 --operation-id op2 --bogus 1`],
    ["missing op id", `python3 plan-state.py transition --repo ${repo3} --expected-revision 2`],
    ["non-integer revision", `python3 plan-state.py transition --repo ${repo3} --expected-revision x --operation-id op2`],
    ["duplicate flag", `python3 plan-state.py transition --repo ${repo3} --expected-revision 2 --expected-revision 3 --operation-id op2`],
  ]) {
    record(`transition parser refuses ${label}`, mod.parseTransitionCommand(bad) === null,
           String(mod.parseTransitionCommand(bad)));
  }
  const goodBind = mod.bindFromToolResult({ cwd: repo3, sessionId: "sess-a", toolName: "bash",
    input: { command: validCmd }, isError: false });
  record("a successful observed transition binds the session to the run", goodBind.bound === true,
         JSON.stringify(goodBind));
  const bPath = join(repo3, ".claude", "plan-session-bindings.json");
  const bMode = statSync(bPath).mode & 0o777;
  const bDoc = JSON.parse(readFileSync(bPath, "utf8"));
  record("binding file is private and names the session, run, root, branch and revision",
         bMode === 0o600 && bDoc.schema === "pi-session-bindings.v1" &&
         bDoc.bindings["sess-a"].session_id === "sess-a" &&
         bDoc.bindings["sess-a"].run_id === "run-1" &&
         bDoc.bindings["sess-a"].revision === 3 &&
         Boolean(bDoc.bindings["sess-a"].project_root) &&
         bDoc.bindings["sess-a"].branch === "run", JSON.stringify(bDoc));
  const state3 = JSON.parse(readFileSync(stPath, "utf8"));
  record("bindingOk accepts only the bound session",
         mod.bindingOk(repo3, state3, "sess-a") === true &&
         mod.bindingOk(repo3, state3, "other") === false);
  for (const [label, args] of [
    ["failed tool call", { isError: true }],
    ["non-bash tool", { toolName: "read" }],
    ["nested tool call", { parentToolCallId: "p1" }],
    ["stale expected revision", { command: validCmd.replace("--expected-revision 2", "--expected-revision 3") }],
    ["unknown operation", { command: validCmd.replace("--operation-id op2", "--operation-id missing") }],
  ]) {
    const session = `neg-${label}`;
    const r = mod.bindFromToolResult({ cwd: repo3, sessionId: session, toolName: args.toolName || "bash",
      input: { command: args.command || validCmd }, isError: args.isError || false,
      parentToolCallId: args.parentToolCallId });
    record(`binding refuses ${label}`, r.bound === false, JSON.stringify(r));
    record(`refused binding ${label} does not name the session`,
           !JSON.parse(readFileSync(bPath, "utf8")).bindings[session]);
  }
  // Ambiguous binding: two sessions bound to the same run fail closed.
  const amb = JSON.parse(readFileSync(bPath, "utf8"));
  amb.bindings["sess-z"] = { ...amb.bindings["sess-a"], session_id: "sess-z" };
  writeFileSync(bPath, JSON.stringify(amb));
  record("two sessions bound to the same run are ambiguous",
         mod.bindingOk(repo3, state3, "sess-a") === false &&
         mod.bindingOk(repo3, state3, "sess-z") === false);
  // Successor session supersedes predecessor on its own observed transition.
  const succ = mod.bindFromToolResult({ cwd: repo3, sessionId: "sess-b", toolName: "bash",
    input: { command: validCmd }, isError: false });
  const afterSucc = JSON.parse(readFileSync(bPath, "utf8"));
  record("a successor's own observed transition supersedes the predecessor binding",
         succ.bound === true && !afterSucc.bindings["sess-a"] &&
         afterSucc.bindings["sess-b"]?.run_id === "run-1" &&
         mod.bindingOk(repo3, state3, "sess-b") === true);
  // Large state still binds (8 MiB limit, not the 64 KiB sample limit).
  const big = makeRepo("big");
  const bigStatePath = join(big.repo, ".claude", "plan-progress.json");
  const bigState = JSON.parse(readFileSync(bigStatePath, "utf8"));
  bigState.padding = "x".repeat(70000);
  writeFileSync(bigStatePath, JSON.stringify(bigState));
  const bigCommand = `python3 plan-state.py transition --repo ${big.repo} --expected-revision 2 --operation-id op1`;
  const bigBind = mod.bindFromToolResult({ cwd: big.repo, sessionId: "sess-big",
    toolName: "bash", input: { command: bigCommand }, isError: false });
  record("a state larger than 64 KiB still binds through the explicit repo", bigBind.bound === true,
         JSON.stringify(bigBind));

  // 6b. Pending-question lifecycle helpers and compaction threshold model override.
  {
    const pRepo = makeRepo("pending").repo;
    const pFilePath = join(pRepo, ".claude", "pending-question.json");
    writeFileSync(pFilePath,
      JSON.stringify({ question: "q?", options: [], asked_at: new Date().toISOString(),
        status: "pending", session_id: "sess-1" }));
    record("pending-question helper matches only its own session",
           mod.pendingQuestionForSession(pRepo, "sess-1") === true &&
           mod.pendingQuestionForSession(pRepo, "sess-other") === false);
    record("pending-question clear refuses a foreign session's marker and keeps it",
           mod.clearPendingQuestion(pRepo, "sess-other") === false && existsSync(pFilePath));
    writeFileSync(pFilePath, JSON.stringify({ question: "q?", status: "answered",
      session_id: "sess-1" }));
    record("answered pending-question marker no longer suppresses continuation",
           mod.pendingQuestionForSession(pRepo, "sess-1") === false);
    writeFileSync(pFilePath, JSON.stringify({ question: "q?", status: "pending",
      session_id: "sess-1" }));
    record("pending-question helper clears the file on resume",
           mod.clearPendingQuestion(pRepo, "sess-1") === true && !existsSync(pFilePath));
    writeFileSync(pFilePath, "{bad");
    record("pending-question clear refuses malformed markers",
           mod.clearPendingQuestion(pRepo, "sess-1") === false && existsSync(pFilePath));
    writeFileSync(pFilePath, JSON.stringify({ question: "x".repeat(9000), options: [],
      asked_at: new Date().toISOString(), status: "pending",
      session_id: "sess-1" }));
    record("pending-question clear refuses oversized markers",
           mod.clearPendingQuestion(pRepo, "sess-1") === false && existsSync(pFilePath));
    rmSync(pFilePath);
    const cRepo = makeRepo("model-override").repo;
    mod.captureSample({ sessionId: "sess-m", cwd: cRepo, provider: "p", modelId: "old",
      modelContextWindow: 1000, usage: { tokens: 500, contextWindow: 1000, percent: 50 },
      settings: settings(), branchEntries: [assistant(500)] });
    const obs2 = mod.observeCompaction({ cwd: cRepo, sessionId: "sess-m", provider: "p",
      modelId: "new", window: 1000,
      settings: { compaction: { reserveTokens: 200,
        modelOverrides: { "p/new": { reserveTokens: 100 } } } },
      tokensBefore: 920, reason: "threshold" });
    record("observed threshold uses the current model override, not the stale entry model",
           obs2.expected === 900 && obs2.delta === 20, JSON.stringify(obs2));
  }

  // 6c. A stage green committed after a null/compaction capture is still recorded.
  {
    const gRepo = makeRepo("green-after-null").repo;
    mod.captureSample({ sessionId: "sess-g", cwd: gRepo, provider: "p", modelId: "m",
      modelContextWindow: 1000, usage: { tokens: 500, contextWindow: 1000, percent: 50 },
      settings: settings(), branchEntries: [assistant(500)] });
    mod.observeCompaction({ cwd: gRepo, sessionId: "sess-g", provider: "p", modelId: "m",
      window: 1000, settings: settings(), tokensBefore: 820, reason: "threshold" });
    git(gRepo, ["commit", "-q", "--allow-empty", "-m", "Stage 1 green"]);
    const newHead = git(gRepo, ["rev-parse", "HEAD"]).trim();
    mod.captureSample({ sessionId: "sess-g", cwd: gRepo, provider: "p", modelId: "m",
      modelContextWindow: 1000, usage: { tokens: 700, contextWindow: 1000, percent: 70 },
      settings: settings(), branchEntries: [assistant(700)] });
    const eg = readStore(gRepo).sessions["sess-g"];
    record("a stage-green commit after a null capture is recorded in the stage ledger",
           Array.isArray(eg.greens) && eg.greens.some((g) => g.stage === 1 &&
             g.after_compaction === true) && eg.head === newHead,
           JSON.stringify(eg));
  }

  // 6d. Shell shapes of the transition command bind, including $PWD, redirects, here-string and option order.
  {
    const { repo: repo7 } = makeRepo("bind-shapes");
    const stPath = join(repo7, ".claude", "plan-progress.json");
    const st = JSON.parse(readFileSync(stPath, "utf8"));
    st.receipts = { op7: { request: "x", receipt: { operation: "transition", operation_id: "op7",
      revision: st.revision, run_id: "run-1", status: "ok" } } };
    writeFileSync(stPath, JSON.stringify(st));
    const shapes = [
      `python3 plan-state.py transition --repo "$PWD" --expected-revision 2 --operation-id op7 2>/dev/null`,
      `python3 plan-state.py transition --repo $(pwd) --expected-revision 2 --operation-id op7 >/dev/null 2>&1`,
      `python3 plan-state.py transition --repo ${repo7} --expected-revision 2 --operation-id op7 <<< '{"phase": "task"}'`,
      `python3 plan-state.py --repo=${repo7} transition --expected-revision 2 --operation-id op7`,
    ];
    record("transition parser and binder accept normal shell shapes",
           shapes.every((cmd) => mod.parseTransitionCommand(cmd)?.op_id === "op7"));
    let allBound = true;
    for (let i = 0; i < shapes.length; i++) {
      const r = mod.bindFromToolResult({ cwd: repo7, sessionId: `shape-${i}`, toolName: "bash",
        input: { command: shapes[i] }, isError: false });
      if (!r.bound) allBound = false;
    }
    record("bindFromToolResult binds $PWD, redirects, here-string and option order", allBound,
           JSON.stringify(shapes));

    // Commands as models write them: the first two are from the 2026-12-26 live run (paths
    // replaced), the rest are the shapes counted in real session histories.
    const T = "python3 /x/skills/executing-plans/scripts/plan-state.py transition";
    const real = [
      `cd ${repo7} && python3 - <<'PY'\nprint(1)\nPY\necho '--- start ---'\necho '{"phase":"task"}' | ${T} --repo "$PWD" --expected-revision 2 --operation-id op7`,
      `cd ${repo7} && echo '{"phase":"task"}' | ${T} --repo "$PWD" --expected-revision 2 --operation-id op7 && python3 -m unittest tests.test_clamp -v`,
      `rev=$(python3 -c "print(2)"); echo '{}' | ${T} --repo . --expected-revision $rev --operation-id op7 >/dev/null`,
      `echo '{}' | ${T} --repo "$PWD" --expected-revision 2 --operation-id op$(date +%s) 2>&1 | tail -1`,
      `echo '{}' | ${T} --repo . --expected-revision "$R" --operation-id "op$N"`,
    ];
    real.forEach((command, i) => {
      const r = mod.bindFromToolResult({ cwd: repo7, sessionId: `real-${i}`, toolName: "bash",
        input: { command }, isError: false });
      record(`a real command shape binds (${i + 1})`, r.bound === true, JSON.stringify(r));
    });
    // The receipt plan-state.py prints is the proof when no transition is visible in the
    // command: the second live run drove plan-state.py from a Python script.
    const line = (over = {}) => JSON.stringify({ operation: "transition", operation_id: "op7",
      revision: st.revision, run_id: "run-1", status: "ok", ...over });
    const script = `python3 - <<'PY'\nimport subprocess\nsubprocess.run(['python3',script,'transition','--repo',cwd])\nPY`;
    const text = (t) => [{ type: "text", text: t }];
    for (const [label, want, over] of [
      ["a receipt printed by a script", true, { content: text(`legacy ok\n${line()}\n\n`) }],
      ["a printed receipt followed by a failing test", true, { content: text(`${line()}\nFAILED (errors=1)`), isError: true }],
      ["a script that prints no receipt", false, { content: text("done") }],
      ["a receipt of another run", false, { content: text(line({ run_id: "run-9" })) }],
      ["a receipt of an older revision", false, { content: text(line({ revision: 1 })) }],
      ["a receipt with an unknown id", false, { content: text(line({ operation_id: "zz" })) }],
      ["a refused transition", false, { content: text(line({ status: "state_error" })) }],
      ["a receipt inside a printed state file", false, { content: text(`{"state": {"receipts": {"op7": {"receipt": ${line()}}}}}`) }],
      ["a receipt printed through a nested call", false, { content: text(line()), parentToolCallId: "p1" }],
    ]) {
      const r = mod.bindFromToolResult({ cwd: repo7, sessionId: `out-${label}`, toolName: "bash",
        input: { command: script }, isError: false, ...over });
      record(`${label} ${want ? "binds" : "never binds"}`, r.bound === want, JSON.stringify(r));
    }
    // A session that adopts a handoff is linked before its first transition. The commands
    // and the receipt are the 2026-12-26 live successor's (paths replaced).
    const S = "S=/x/skills/executing-plans/scripts";
    const hid = "h-a7ee187d1342b57b2eb8";
    const resumeId = `resume-handoff-${hid}`;
    const write = (repo, change) => {
      const p = join(repo, ".claude", "plan-progress.json");
      const doc = JSON.parse(readFileSync(p, "utf8"));
      writeFileSync(p, JSON.stringify({ ...doc, ...change }));
    };
    const blocker = (disposition, over = {}) => ({ blocker: null, disposition,
      operation: "set-blocker", operation_id: resumeId, revision: 3, run_id: "run-1", status: "ok", ...over });
    const resume = `cd REPO; ${S}\nprintf '%s' '{"disposition": "working"}' | python3 "$S/plan-state.py" --repo . --expected-revision 2 --operation-id ${resumeId} set-blocker; echo "RESUME_EXIT=$?"`;
    for (const [label, want, disposition, over] of [
      ["resuming a held run", true, "working", {}],
      ["putting a run on hold for a handoff", false, "handoff", {}],
      ["putting a run on hold for the owner", false, "awaiting_owner_decision", {}],
      ["a resume of another run", false, "working", { run_id: "run-9" }],
      ["a resume the state has moved past", false, "working", { revision: 2 }],
    ]) {
      const { repo } = makeRepo(`resume-${label.replaceAll(" ", "-")}`);
      write(repo, { disposition, receipts: { [resumeId]: { request: "x", receipt: blocker(disposition) } } });
      const r = mod.bindFromToolResult({ cwd: repo, sessionId: "successor", toolName: "bash",
        input: { command: resume.replace("REPO", repo) }, isError: false,
        content: text(`${JSON.stringify(blocker(disposition, over))}\nRESUME_EXIT=0\n`) });
      record(`${label} ${want ? "links the session" : "never links"}`, r.bound === want, JSON.stringify(r));
      if (want) {
        const state = JSON.parse(readFileSync(join(repo, ".claude", "plan-progress.json"), "utf8"));
        record("the resumed run belongs to the successor alone",
               mod.bindingOk(repo, state, "successor") && !mod.bindingOk(repo, state, "sess-1"));
      }
    }

    // Into another folder the successor inits its own run, so only accept shows the adoption.
    const accept = `cd REPO; ${S}; python3 "$S/handoff-envelope.py" accept --root . --handoff-root SOURCE --handoff-id ${hid} --plan REPO/plan.md; echo "ACCEPT_EXIT=$?"; ls -la .claude`;
    const { repo: source } = makeRepo("handoff-source");
    const adopt = (name, { change = {}, envelope = {}, command = accept, printed = true, over = {} } = {}) => {
      const { repo } = makeRepo(name);
      write(repo, { phase: "preflight", receipts: { init: { request: "x", receipt: {
        operation: "init", operation_id: "init", revision: 3, run_id: "run-1", status: "ok" } } }, ...change });
      const file = join(source, ".claude", "handoffs", `${hid}.accepted.json`);
      mkdirSync(dirname(file), { recursive: true });
      writeFileSync(file, JSON.stringify({ protocol: "planning-handoff", version: 2,
        event: "HANDOFF_ACCEPTED", handoff_id: hid, managed_session_id: "live-successor",
        timestamp: "2026-12-26T23:26:28Z", plan: join(repo, "plan.md"), ...envelope }) + "\n");
      return mod.bindFromToolResult({ cwd: repo, sessionId: "successor", toolName: "bash",
        input: { command: command.replaceAll("REPO", repo).replace("SOURCE", source) }, isError: false,
        content: text(`${printed ? file : "no-ready"}\nACCEPT_EXIT=0\ntotal 24\n`), ...over });
    };
    for (const [label, want, options] of [
      ["accepting a handoff from another folder", true, {}],
      ["a refused accept", false, { printed: false }],
      ["an accepted handoff for another plan", false, { envelope: { plan: "/elsewhere/plan.md" } }],
      ["a failed handoff", false, { envelope: { event: "HANDOFF_FAILED" } }],
      ["an accept while the run is on hold", false, { change: { disposition: "handoff" } }],
      ["listing the accepted file", false, { command: "ls SOURCE/.claude/handoffs/*" }],
      ["an accept inside a nested call", false, { over: { parentToolCallId: "p1" } }],
    ]) {
      const r = adopt(`adopt-${label.replaceAll(" ", "-")}`, options);
      record(`${label} ${want ? "links the session" : "never links"}`, r.bound === want, JSON.stringify(r));
    }
    for (const [label, tail] of [
      ["an id whose fixed part differs", `--expected-revision 2 --operation-id gate$(date +%s)`],
      ["an id with no fixed part", `--expected-revision 2 --operation-id "$ID"`],
      ["a stale revision beside a variable id", `--expected-revision 1 --operation-id op$(date +%s)`],
    ]) {
      const r = mod.bindFromToolResult({ cwd: repo7, sessionId: `real-bad-${label}`, toolName: "bash",
        input: { command: `${T} --repo "$PWD" ${tail}` }, isError: false });
      record(`${label} never binds`, r.bound === false, JSON.stringify(r));
    }
  }

  // 7. Unsafe store paths and writer hardening.
  const { repo: repo4, head: head4 } = makeRepo("unsafe");
  mkdirSync(join(repo4, ".claude"), { recursive: true });
  const outside = join(scratch, "outside.json");
  writeFileSync(outside, "{\"outside\": true}\n");
  const store4 = join(repo4, ".claude", "plan-context.json");
  symlinkSync(outside, store4);
  const capSym = mod.captureSample({ sessionId: "sess-u", cwd: repo4, provider: "p", modelId: "m",
    modelContextWindow: 1000, usage: { tokens: 500, contextWindow: 1000, percent: 50 },
    settings: settings(), branchEntries: [assistant(500)] });
  const replaced = readFileSync(store4, "utf8");
  record("capture replaces a symlinked sample without writing through it",
         capSym.written === true && !statSync(store4).isSymbolicLink() &&
         readFileSync(outside, "utf8") === "{\"outside\": true}\n" &&
         JSON.parse(replaced).sessions["sess-u"].tokens === 500, replaced.slice(0, 120));
  const claudeReal = join(repo4, ".claude");
  const moved = join(scratch, "claude-moved");
  renameSync(claudeReal, moved);
  symlinkSync(moved, claudeReal);
  const symDirCap = mod.captureSample({ sessionId: "sess-u2", cwd: repo4, provider: "p", modelId: "m",
    modelContextWindow: 1000, usage: { tokens: 500, contextWindow: 1000, percent: 50 },
    settings: settings(), branchEntries: [assistant(500)] });
  const symDirRead = mod.readStore(repo4);
  record("a symlinked .claude directory is refused by reads and writes",
         symDirCap.written === false && symDirRead === null, JSON.stringify(symDirCap));
  // Oversized store read is refused.
  const { repo: repo5 } = makeRepo("bigstore");
  writeFileSync(join(repo5, ".claude", "plan-context.json"),
                "{" + " ".repeat(64 * 1024 + 10) + "}");
  record("an oversized telemetry store is refused", mod.readStore(repo5) === null);
  // FIFO sidecar does not block a read.
  const { repo: repo6 } = makeRepo("fifo");
  const fifo = join(repo6, ".claude", "plan-context.json");
  spawnSync("mkfifo", [fifo]);
  const fifoStart = Date.now();
  const fifoRead = mod.readStore(repo6);
  record("a FIFO telemetry store is refused without blocking",
         fifoRead === null && Date.now() - fifoStart < 3000, String(fifoRead));
}

try {
  await main();
} catch (error) {
  results.push({ name: "node usage harness ran to completion", ok: false,
                 detail: error?.stack || String(error) });
} finally {
  try { rmSync(scratch, { recursive: true, force: true }); } catch {}
  writeFileSync(RESULT, JSON.stringify(results), { encoding: "utf8" });
}
"""


def node_harness():
    check("built Pi output, telemetry helper and context-usage override exist",
          OUT.is_dir() and TELEMETRY.is_file() and CU.is_file(), str(CU))
    if not OUT.is_dir() or not TELEMETRY.is_file() or not CU.is_file():
        return False
    with tempfile.TemporaryDirectory(prefix="pi-usage-node-") as t:
        result_file = Path(t) / "results.json"
        env = {
            **os.environ,
            "TELEMETRY_MODULE": str(TELEMETRY.resolve()),
            "PACKAGE_ROOT": str(OUT.resolve()),
            "RESULT_FILE": str(result_file),
        }
        r = subprocess.run(["node", "--input-type=module", "-"], input=JS,
                           capture_output=True, text=True, timeout=180, env=env, cwd=str(REPO))
        if not result_file.is_file():
            check("telemetry node harness produced results", False,
                  f"exit {r.returncode}: {(r.stderr or r.stdout)[-800:]}")
            return False
        results = json.loads(result_file.read_text(encoding="utf-8"))
        for row in results:
            check(row["name"], row.get("ok") is True, row.get("detail", ""))
        if r.returncode != 0:
            check("telemetry node harness exited cleanly", False,
                  f"exit {r.returncode}: {(r.stderr or r.stdout)[-500:]}")
        return True


def node_integration(repo):
    script = r"""
import { pathToFileURL } from "node:url";
const t = await import(pathToFileURL(process.env.TELEMETRY_MODULE).href);
const repo = process.env.INTEGRATION_REPO;
const bind = t.bindFromToolResult({ cwd: repo, sessionId: "sess-int", toolName: "bash",
  input: { command: `python3 plan-state.py transition --repo ${repo} --expected-revision 2 --operation-id op1` },
  isError: false });
const cap = t.captureSample({ sessionId: "sess-int", cwd: repo, provider: "provider", modelId: "model",
  modelContextWindow: 1000, usage: { tokens: 500, contextWindow: 1000, percent: 50 },
  settings: { compaction: { reserveTokens: 200, keepRecentTokens: 100 } },
  branchEntries: [{ type: "message", message: { role: "assistant", stopReason: "end",
    usage: { input: 500, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 500 } } }] });
console.log(JSON.stringify({ bind, cap }));
"""
    r = subprocess.run(["node", "--input-type=module", "-"], input=script,
                       capture_output=True, text=True, timeout=60,
                       env={**os.environ, "TELEMETRY_MODULE": str(TELEMETRY.resolve()),
                            "INTEGRATION_REPO": str(repo)})
    return r.returncode == 0, r.stdout + r.stderr


def python_checks():
    core = load(CORE_CU, "core_context_usage")
    fork = load(CU, "pi_context_usage")

    # 1. Both policy boundaries agree with core verdict precedence.
    def result(pct=10.0, proj=None, last=None, boundary=False, unknown=None,
               requested=False, closeout=False, other=None, disjoint=None):
        return {
            "now": 500, "window": 1000, "window_source": "sample, session s",
            "limit": 1000, "limit_source": "window", "pct": pct,
            "stage_costs": [], "last_stage_cost": last,
            "projected_pct": pct if proj is None else proj,
            "session": "s", "store": "/x", "compactions": 0,
            "disjoint": disjoint, "_disjoint_why": "test",
            "_sub_plan_boundary": boundary, "_requested": requested,
            "_other_root": other, "_other_root_why": None,
            "_closeout_owed": closeout, "_unknown": unknown,
        }
    cases = [
        ("handoff below", result(79.9, 79.9, 0)),
        ("handoff at", result(80.0, 80.0, 0)),
        ("handoff above", result(80.1, 80.1, 0)),
        ("fit below", result(70.0, 89.9, 100)),
        ("fit at", result(70.0, 90.0, 100)),
        ("fit above", result(70.0, 90.1, 100)),
        ("first stage below", result(79.9, None, None)),
        ("first stage at", result(80.0, None, None)),
        ("first stage above", result(80.1, None, None)),
        ("subplan floor below", result(24.9, 24.9, 0, boundary=True)),
        ("subplan floor at", result(25.0, 25.0, 0, boundary=True)),
        ("subplan floor above", result(25.1, 25.1, 0, boundary=True)),
        ("dead weight", result(30.0, 30.0, 0, disjoint=True)),
        ("unknown", result(unknown="no sample")),
        ("owner rollover", result(10.0, 10.0, 0, requested=True)),
        ("other root", result(10.0, 10.0, 0, other="/other")),
        ("closeout owed", result(99.0, 99.0, 0, closeout=True, requested=True)),
        ("closeout precedence", result(10.0, 10.0, 0, closeout=True, other="/other")),
    ]
    for name, res in cases:
        a, b = core.verdict(dict(res)), fork.verdict(dict(res))
        check(f"verdict agrees with core: {name}", a == b, f"core={a} fork={b}")

    with tempfile.TemporaryDirectory() as t:
        t = Path(t)

        # 2. Fresh sample, CLI sources, model/session checks and projections.
        repo = t / "repo"
        make_repo(repo)
        write_store(repo, store(repo, {"sess-1": entry(repo)}))
        rc, doc, err = cu(repo)
        check("fresh sample reports exact context, session and usage source",
              rc == 0 and doc.get("verdict") == "continue" and doc.get("now") == 500
              and doc.get("window") == 1000 and doc.get("limit") == 1000
              and doc.get("limit_source") == "window" and doc.get("pct") == 50.0
              and doc.get("session") == "sess-1" and doc.get("usage_source") == "actual",
              (doc, err))
        rc, doc, _ = cu(repo, "--limit", "500")
        check("--limit wins with limit_source flag and affects the verdict",
              doc.get("limit") == 500 and doc.get("limit_source") == "flag"
              and doc.get("pct") == 100.0 and doc.get("verdict") == "handoff", doc)
        rc, doc, _ = cu(repo, "--window", "2000")
        check("--window sets window_source and percentages",
              doc.get("window") == 2000 and doc.get("window_source") == "--window"
              and doc.get("pct") == 25.0, doc)
        write_store(repo, store(repo, {"sess-1": entry(repo, tokens=600, limit=800)}))
        rc, doc, _ = cu(repo)
        check("an exact sample limit is used with limit_source sample",
              doc.get("limit") == 800 and doc.get("limit_source") == "sample"
              and doc.get("pct") == 75.0, doc)
        rc, doc, _ = cu(repo, "--model", "provider/model")
        check("matching --model is accepted", doc.get("verdict") != "unknown", doc)
        rc, doc, _ = cu(repo, "--model", "other-model")
        check("wrong --model is unknown", doc.get("verdict") == "unknown"
              and "model" in doc.get("reason", ""), doc)
        rc, doc, _ = cu(repo, env={"PI_MODEL": "other-model"})
        check("wrong PI_MODEL is unknown", doc.get("verdict") == "unknown"
              and "model" in doc.get("reason", ""), doc)
        # What Pi 1.11.0 really gives a bash command, beside the sample it wrote.
        real = json.loads(FIXTURE.read_text())
        host_env, fields = real["bash_tool_env"], real["sample_model_fields"]
        write_store(repo, store(repo, {"sess-1": entry(repo, **fields)}))
        rc, doc, _ = cu(repo, env=host_env)
        check("Pi's own PI_PROVIDER and PI_MODEL match the sample of the same session",
              doc.get("verdict") == "continue" and doc.get("now") == 500, doc)
        rc, doc, _ = cu(repo, "--model", fields["model_id"])
        check("a bare --model id matches the sample", doc.get("verdict") == "continue", doc)
        for label, change in (("model", {"PI_MODEL": "switched"}),
                              ("provider", {"PI_PROVIDER": "switched"})):
            rc, doc, _ = cu(repo, env={**host_env, **change})
            check(f"a sample from before a {label} switch is unknown",
                  doc.get("verdict") == "unknown" and "switched" in doc.get("reason", ""), doc)
        write_store(repo, store(repo, {"sess-1": entry(repo, tokens=600, limit=800)}))
        rc, doc, _ = cu(repo, env={"PI_PLAN_SESSION_ID": "other-session"})
        check("a foreign driving session is unknown", doc.get("verdict") == "unknown"
              and "session" in doc.get("reason", ""), doc)
        rc, doc, _ = cu(repo, env={"PI_PLAN_SESSION_ID": "sess-1"})
        check("matching PI_PLAN_SESSION_ID is accepted", doc.get("verdict") != "unknown", doc)

        # 3. Policy boundaries through the real CLI with a stage cost in the store.
        write_store(repo, store(repo, {"sess-1": entry(
            repo, tokens=700, greens=[{"sub_plan": None, "stage": 1, "cost": 200,
                                       "from": 500, "at": 700, "after_compaction": False}])}))
        rc, doc, _ = cu(repo)
        check("fit boundary at 90% projects to continue",
              doc.get("pct") == 70.0 and doc.get("last_stage_cost") == 200
              and doc.get("projected_pct") == 90.0 and doc.get("verdict") == "continue", doc)
        write_store(repo, store(repo, {"sess-1": entry(
            repo, tokens=701, greens=[{"sub_plan": None, "stage": 1, "cost": 200,
                                       "from": 500, "at": 701, "after_compaction": False}])}))
        rc, doc, _ = cu(repo)
        check("fit boundary above 90% hands off",
              doc.get("projected_pct") == 90.1 and doc.get("verdict") == "handoff", doc)
        write_store(repo, store(repo, {"sess-1": entry(
            repo, tokens=800, greens=[{"sub_plan": None, "stage": 1, "cost": 100,
                                       "from": 400, "at": 800, "after_compaction": False}])}))
        rc, doc, _ = cu(repo)
        check("handoff boundary at 80% continues",
              doc.get("pct") == 80.0 and doc.get("projected_pct") == 90.0
              and doc.get("verdict") == "continue", doc)
        write_store(repo, store(repo, {"sess-1": entry(
            repo, tokens=801, greens=[{"sub_plan": None, "stage": 1, "cost": 100,
                                       "from": 400, "at": 801, "after_compaction": False}])}))
        rc, doc, _ = cu(repo)
        check("handoff boundary above 80% hands off",
              doc.get("verdict") == "handoff" and "rule context" in doc.get("reason", ""), doc)

        # 4. Null, malformed, stale, foreign, disabled and wrong-model inputs.
        for label, bad in [
            ("null tokens", entry(repo, tokens=None)),
            ("negative tokens", entry(repo, tokens=-5)),
            ("float tokens", entry(repo, tokens=1.5)),
            ("zero window", entry(repo, window=0)),
            ("missing model", {k: v for k, v in entry(repo).items() if k != "model"}),
            ("missing session id", {k: v for k, v in entry(repo).items() if k != "session_id"}),
            ("usage source null", entry(repo, source="null")),
            ("missing usage source", {k: v for k, v in entry(repo).items() if k != "usage_source"}),
            ("subagent session marker", entry(repo, root_session_id="parent-9")),
        ]:
            write_store(repo, store(repo, {"sess-1": bad}))
            rc, doc, _ = cu(repo)
            check(f"{label} returns unknown with null numbers",
                  rc == 0 and doc.get("verdict") == "unknown" and doc.get("now") is None
                  and doc.get("pct") is None, doc)

        orig = store(repo, {"sess-1": entry(repo, tokens=500)})
        write_store(repo, orig)
        rc, good, _ = cu(repo)
        check("valid sample reads before stale/foreign mutations",
              good.get("verdict") == "continue" and good.get("now") == 500, good)

        def mutate(fn):
            doc = copy.deepcopy(orig)
            fn(doc)
            write_store(repo, doc)

        for label, fn, want in [
            ("stale sample", lambda d: d["sessions"]["sess-1"].__setitem__("updated", iso(-5)), "min old"),
            ("future sample", lambda d: d["sessions"]["sess-1"].__setitem__("updated", iso(5)), "future"),
            ("foreign run", lambda d: d["sessions"]["sess-1"].__setitem__("run_id", "other"), "run"),
            ("foreign session project", lambda d: d["sessions"]["sess-1"].__setitem__(
                "project_root", str(t / "other")), "worktree"),
            ("foreign store project", lambda d: d.__setitem__("project_root", str(t / "other")), "worktree"),
            ("foreign branch", lambda d: d["sessions"]["sess-1"].__setitem__("branch", "other"), "branch"),
            ("stale revision", lambda d: d["sessions"]["sess-1"].__setitem__("revision", 99), "revision"),
            ("disabled session", lambda d: d["sessions"]["sess-1"].__setitem__("enabled", False), "disabled"),
            ("disabled store", lambda d: d.__setitem__("disabled", True), "disabled"),
            ("foreign active session", lambda d: d.__setitem__("active_session", "other-session"), "sample"),
        ]:
            mutate(fn)
            rc, doc, _ = cu(repo)
            check(f"{label} is unknown", doc.get("verdict") == "unknown"
                  and doc.get("now") is None and (not want or want in doc.get("reason", "").lower()
                                                  or label == "foreign active session"),
                  doc)

        # Wrong model and missing/foreign binding.
        write_store(repo, orig)
        rc, doc, _ = cu(repo, "--model", "provider/other")
        check("wrong --model is unknown", doc.get("verdict") == "unknown"
              and "model" in doc.get("reason", ""), doc)
        write_store(repo, orig)
        (repo / ".claude" / "plan-session-bindings.json").unlink()
        rc, doc, _ = cu(repo)
        check("an unbound session is unknown even with a fresh sample",
              doc.get("verdict") == "unknown" and "transition" in doc.get("reason", ""), doc)
        write_binding(repo, session="other-session")
        rc, doc, _ = cu(repo)
        check("a sample whose session has no binding is unknown",
              doc.get("verdict") == "unknown", doc)
        write_binding(repo, sessions=["sess-1", "sess-2"])
        rc, doc, _ = cu(repo)
        check("two bindings for the same run are ambiguous and unknown",
              doc.get("verdict") == "unknown", doc)
        write_binding(repo, session="sess-1")

        # 5. Unsafe store/binding paths and size.
        outside = t / "outside.json"
        outside.write_text(json.dumps(orig))
        sidecar = repo / ".claude" / "plan-context.json"
        sidecar.unlink()
        sidecar.symlink_to(outside)
        rc, doc, _ = cu(repo)
        check("a symlinked sample is refused as unknown", doc.get("verdict") == "unknown", doc)
        sidecar.unlink()
        os.mkfifo(sidecar)
        rc, doc, _ = cu(repo)
        check("a FIFO sample is refused without blocking", doc.get("verdict") == "unknown", doc)
        sidecar.unlink()
        sidecar.write_bytes(b"{" + b" " * (64 * 1024 + 10) + b"}")
        rc, doc, _ = cu(repo)
        check("an oversized sample is unknown", doc.get("verdict") == "unknown", doc)
        sidecar.unlink()
        sidecar.write_text(json.dumps(orig))
        repo2 = t / "repo2"
        make_repo(repo2)
        real_claude = repo2 / ".claude"
        moved = t / "real-claude"
        real_claude.rename(moved)
        real_claude.symlink_to(moved)
        write_store(repo2, store(repo2, {"sess-1": entry(repo2)}))
        rc, doc, _ = cu(repo2)
        check("a symlinked .claude directory is refused", doc.get("verdict") == "unknown", doc)

        # Hardened state reads in the override: symlink and FIFO never yield a sample.
        for label, make in [
            ("symlink", lambda p, out: p.symlink_to(out)),
            ("fifo", lambda p, out: os.mkfifo(p)),
        ]:
            rsu = t / f"state-{label}"
            make_repo(rsu)
            write_store(rsu, store(rsu, {"sess-1": entry(rsu)}))
            sp = rsu / ".claude" / "plan-progress.json"
            outside_state = t / f"outside-state-{label}.json"
            outside_state.write_text(sp.read_text())
            sp.unlink()
            make(sp, outside_state)
            started = datetime.datetime.now()
            rc, doc, _ = cu(rsu)
            took = (datetime.datetime.now() - started).total_seconds()
            check(f"a {label} run state is refused as unknown without blocking",
                  rc == 0 and doc.get("verdict") == "unknown" and took < 5, (doc, took))

        # 6. End-to-end TS capture+bind read by the Python override.
        repo3 = t / "integration"
        make_repo(repo3, bind=False)
        ok_node, out = node_integration(repo3)
        check("node telemetry capture and binding ran for integration", ok_node, out[-500:])
        rc, doc, _ = cu(repo3)
        check("the Python override reads the TS-written bound sample",
              rc == 0 and doc.get("verdict") == "continue" and doc.get("now") == 500
              and doc.get("limit") == 800 and doc.get("limit_source") == "sample"
              and doc.get("pct") == 62.5 and doc.get("session") == "sess-int"
              and doc.get("usage_source") == "actual", (doc, out[-200:]))

    return True


def main():
    node_harness()
    python_checks()
    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
