// run-card.ts: at the first step after a compaction, the session driving a plan run gets the
// card run-card.py prints, added to the step's messages, so it stands before the model's next
// answer. Another session, no run, a failed compaction, an answer already given, or a script
// that fails or hangs adds nothing, and the hook never throws. The driver is recorded with the
// continue hook switched off too.
import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { appendFileSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { call, fire, loadIndex, makePackage, pluginOf, recordingCtx, scratch, SHIPPED, SRC } from "./helpers.mjs";

const STATE = join(SHIPPED, "skills/executing-plans/scripts/plan-state.py");
const FIRST_LINE = "PLAN RUN IN FLIGHT";
const { createRunCard } = await import(join(SRC, "run-card.ts"));

function repoWithRun(run = true) {
  const dir = scratch("card");
  execFileSync("git", ["init", "-q", "--template=", dir]);
  writeFileSync(join(dir, "plan.md"), "# Plan\n\n## Stage 1: s\n\n### Task 1.1: count the herons\n- **Status:** [ ]\n");
  const op = (verb, rev, payload) => execFileSync("python3", [STATE, verb, "--repo", dir, "--expected-revision", String(rev),
    "--operation-id", `o${rev}`], { input: JSON.stringify(payload), stdio: ["pipe", "ignore", "pipe"] });
  if (run) {
    op("init", 0, { plan: join(dir, "plan.md"), source: "test owner", scope: "plan" });
    op("transition", 1, { phase: "task", stage: 1, task: "1.1", task_desc: "count the herons" });
  }
  return dir;
}

let ids = 0;
const compacted = (status = "completed") => ({ type: "compaction", id: `msg_${++ids}`, status, reason: "auto" });
/** The finished shell call with which `sessionID` last wrote the run in `at`. */
function wrote(sessionID, at) {
  let run = "none";
  try { run = JSON.parse(readFileSync(join(at, ".claude/plan-progress.json"), "utf8")).run_id; } catch { /* no run */ }
  const text = `{"operation": "transition", "operation_id": "t", "revision": 2, "run_id": "${run}", "status": "ok"}`;
  return { tool: "shell", sessionID, id: "c1", status: "completed", result: { content: [{ type: "text", text }] },
           input: { command: `python3 plan-state.py transition --repo '${at}'` } };
}

async function plugin({ directory, driver = "ses_a", at = directory, pkg = makePackage(), setup } = {}) {
  const prev = process.env.OPENCODE_PLAN_CONTINUE;
  process.env.OPENCODE_PLAN_CONTINUE = "0";
  try {
    const { ctx, rec } = recordingCtx({ directory });
    assert.equal(await call(setup ?? pluginOf(await loadIndex(pkg)).setup, ctx), "ok");
    if (driver) assert.equal(await fire(rec, "tool.execute.after", wrote(driver, at)), "ok");
    return rec;
  } finally {
    if (prev === undefined) delete process.env.OPENCODE_PLAN_CONTINUE; else process.env.OPENCODE_PLAN_CONTINUE = prev;
  }
}

/** The messages one step gets when the session's context is `messages`. */
async function step(rec, { sessionID = "ses_a", messages = [compacted()], first = false } = {}) {
  rec.messages[sessionID] = messages;
  const event = { sessionID, first, messages: [] };
  assert.equal(await fire(rec, "session.experimental.step", event), "ok");
  return event.messages;
}

test("the driving session gets the card at the first step after a compaction, once", async () => {
  const rec = await plugin({ directory: repoWithRun() });
  const got = await step(rec);
  assert.equal(got.length, 1);
  assert.ok(got[0].text.startsWith(FIRST_LINE), got[0].text.slice(0, 80));
  assert.match(got[0].text, /count the herons/);
  assert.equal((await step(rec)).length, 1, "a second compaction gets its own");
});

test("after a server restart the compaction still waiting for an answer gets it", async () => {
  const directory = repoWithRun();
  await plugin({ directory });                                 // writes the driver record
  const rec = await plugin({ directory, driver: null });       // a new process
  assert.equal((await step(rec, { first: true })).length, 1);
});

test("a compaction applied between two steps gets its card at the second, with no event heard", async () => {
  const rec = await plugin({ directory: repoWithRun() });
  const old = compacted(), next = compacted();
  await step(rec, { messages: [old] });
  assert.deepEqual(await step(rec, { messages: [old, { type: "assistant" }] }), [], "the old one again");
  assert.deepEqual(await step(rec, { messages: [{ ...next, status: "running" }] }), [], "not done yet");
  assert.equal((await step(rec, { messages: [next] })).length, 1);
  assert.deepEqual(await step(rec, { messages: [next, { type: "synthetic", metadata: { source: "run-card" } }] }), [], "once");
});

test("a new process adds none where the card is there, or the session has answered since", async () => {
  const directory = repoWithRun();
  await plugin({ directory });
  for (const after of [{ type: "synthetic", metadata: { source: "run-card" } }, { type: "assistant" }]) {
    const rec = await plugin({ directory, driver: null });
    assert.deepEqual(await step(rec, { messages: [compacted(), after], first: true }), []);
  }
});

test("a run in a worktree is found where the session last wrote it", async () => {
  const main = repoWithRun(false);
  const rec = await plugin({ directory: main, at: repoWithRun() });
  assert.match((await step(rec))[0].text, /count the herons/);
});

/** Dates the run in `at` a day back, as one a crashed session left. */
function age(at) {
  execFileSync("python3", ["-c", `
import json, sys
sys.path.insert(0, sys.argv[1])
import plan_state
p = sys.argv[2] + "/.claude/plan-progress.json"
s = json.load(open(p))
s["updated"] = "2026-01-01T00:00:00Z"
s["integrity"] = plan_state.digest({k: v for k, v in s.items() if k != "integrity"})
json.dump(s, open(p, "w"))
`, join(SHIPPED, "skills/executing-plans/scripts"), at]);
}

test("a session whose own run is stale or finished gets no other worktree's card", async () => {
  const mine = repoWithRun();
  const git = (...a) => execFileSync("git", ["-C", mine, "-c", "user.name=t", "-c", "user.email=probe@invalid", ...a], { stdio: "ignore" });
  writeFileSync(join(mine, ".gitignore"), ".claude/\n");
  git("add", "-A"); git("commit", "-qm", "base");
  const other = join(scratch("wt"), "w");
  git("worktree", "add", "-q", "-b", "side", other);
  const op = (at, verb, rev, payload) => execFileSync("python3", [STATE, verb, "--repo", at, "--expected-revision", String(rev),
    "--operation-id", `w${rev}${verb}`], { input: JSON.stringify(payload), stdio: ["pipe", "ignore", "pipe"] });
  op(other, "init", 0, { plan: join(other, "plan.md"), source: "test owner", scope: "plan" });
  const rec = await plugin({ directory: mine });
  assert.equal((await step(rec)).length, 1, "while its run is in flight");
  age(mine);
  assert.deepEqual(await step(rec), [], "red if a stale run is swapped for the other session's");
  const again = await plugin({ directory: mine });
  appendFileSync(join(mine, "plan.md"), "\n**Completed:** 2026-12-01 — done\n");
  op(mine, "finish", 2, { evidence: "test" });
  assert.deepEqual(await step(again), [], "red if a finished run is swapped for the other session's");
});

test("another session, no run, or a compaction that failed adds nothing", async () => {
  const rec = await plugin({ directory: repoWithRun() });
  assert.deepEqual(await step(rec, { sessionID: "ses_side" }), []);
  assert.deepEqual(await step(rec, { messages: [{ type: "user" }, compacted("failed")] }), []);
  assert.deepEqual(await step(rec, { messages: null }), []);
  assert.deepEqual(await step(await plugin({ directory: repoWithRun(false) })), []);
});

test("a card script that fails, hangs or is missing adds nothing and throws nothing", async () => {
  const directory = repoWithRun();
  for (const body of ["print('PLAN')", "import sys; print('PLAN'); sys.exit(1)", "import time; print('PLAN', flush=True); time.sleep(30)", null]) {
    const pkg = makePackage();
    const script = join(pkg, "skills/executing-plans/scripts/run-card.py");
    mkdirSync(join(pkg, "skills/executing-plans/scripts"), { recursive: true });
    if (body) writeFileSync(script, body); else execFileSync("rm", ["-f", script]);
    const mod = await import(join(pkg, "src/run-card.ts"));
    const drv = await import(join(pkg, "src/plan-continue.ts"));
    const setup = async (ctx) => { await drv.createRunDriver()(ctx); await mod.createRunCard({ timeoutMs: 3000 })(ctx); };
    // The first body is a script that works: the same setup does get its card.
    assert.equal((await step(await plugin({ directory, setup }))).length, body === "print('PLAN')" ? 1 : 0, String(body));
  }
});
