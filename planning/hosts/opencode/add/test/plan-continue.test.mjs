// plan-continue.ts: unless OPENCODE_PLAN_CONTINUE is 0, an `experimental.idle` turn end of the
// session driving a plan run (the one whose shell command last wrote the run's state) whose
// owned run is in flight and records no stop admits one synthetic message carrying the reason
// the core classifier returns. Another session, a side chat, is never continued. A recorded stop, a finished run (but for
// one whose master is owed its own close-out), no run, the cap, an
// interrupted turn, a child session, pending background work, the variable at 0, or a missing
// or crashing classifier admits nothing, and the hook never throws. The count survives a
// server restart: it lives in the repo's .claude/.
import { describe, test, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { appendFileSync, chmodSync, existsSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { call, fire, loadIndex, makePackage, pluginOf, recordingCtx, scratch, SHIPPED } from "./helpers.mjs";

const STATE = join(SHIPPED, "skills/executing-plans/scripts/plan-state.py");
const CLASSIFIER = join(SHIPPED, "hooks/plan_continue_classify.py");
const SID = "ses_main";
const KEYS = ["OPENCODE_PLAN_CONTINUE", "OPENCODE_PLAN_CONTINUE_MAX"];

let op = 0;
function state(repo, verb, rev, payload) {
  return execFileSync("python3", [STATE, verb, "--repo", repo, "--expected-revision", String(rev),
    "--operation-id", `op-${++op}`], { input: JSON.stringify(payload), stdio: ["pipe", "pipe", "pipe"], encoding: "utf8" });
}

/** A git repo whose owned run is at `how`: working (in a task), blocked, finished, or none. */
function repoAt(how = "working") {
  const dir = scratch("repo");
  execFileSync("git", ["init", "-q", "--template=", dir], { stdio: "ignore" });
  writeFileSync(join(dir, ".gitignore"), ".claude/\n");
  writeFileSync(join(dir, "plan.md"), "# Plan\n\n## Stage 1: s\n\n### Task 1.1: t\n- **Status:** [ ]\n");
  if (how === "none") return dir;
  state(dir, "init", 0, { plan: join(dir, "plan.md"), source: "test owner", scope: "plan" });
  state(dir, "transition", 1, { phase: "task", stage: 1, task: "1.1", task_desc: "t" });
  if (how === "blocked") {
    state(dir, "set-blocker", 2, { disposition: "awaiting_owner_decision", prevented_operation: "Task 1.1",
                                   evidence: "test", dependency: "owner", remaining_work: ["Task 1.1"] });
  } else if (how === "handoff") {
    state(dir, "set-blocker", 2, { disposition: "handoff", prevented_operation: "Task 1.1", evidence: "test",
                                   dependency: "a fresh session", remaining_work: ["Task 1.1"],
                                   reason: "rule context: test", handoff_id: "h-0123456789abcdef0123" });
  } else if (how === "finished") {
    appendFileSync(join(dir, "plan.md"), "\n**Completed:** 2026-12-01 — done\n");
    state(dir, "finish", 2, { evidence: "test" });
  }
  return dir;
}

const said = (text) => ({ type: "assistant", content: [{ type: "text", text }], finish: "stop" });

/** The `shell` tool's execute.after for a completed command run by `sessionID`. */
const ran = (command, sessionID = SID, status = "completed", text = "") => ({
  tool: "shell", sessionID, agent: "build", messageID: "msg_1", id: `call_${++op}`, codemode: false,
  input: { command, description: "run it" }, status,
  result: { output: "", content: [{ type: "text", text }], metadata: {} },
});
/** What plan-state.py printed for the last write of the run in `repo`; "" with no run. */
const receipt = (repo) => {
  try {
    const { run_id, revision } = JSON.parse(readFileSync(join(repo, ".claude/plan-progress.json"), "utf8"));
    return `{"operation": "transition", "operation_id": "t1", "revision": ${revision}, "run_id": "${run_id}", "status": "ok"}\n`;
  } catch {
    return "";
  }
};
const TRANSITION = `echo '{"phase":"task"}' | python3 ${STATE} transition --repo . --expected-revision 2 --operation-id t1`;
const drive = (rec, sessionID = SID, command = TRANSITION, text = receipt(rec.repo)) =>
  fire(rec, "tool.execute.after", ran(command, sessionID, "completed", text));

async function plugin({ repo, pkg = makePackage(), on = "1", max, messages = [said("Task 1.1 is done.")], session, others = {}, driven = true } = {}) {
  if (on === null) delete process.env.OPENCODE_PLAN_CONTINUE; else process.env.OPENCODE_PLAN_CONTINUE = on;
  if (max === undefined) delete process.env.OPENCODE_PLAN_CONTINUE_MAX; else process.env.OPENCODE_PLAN_CONTINUE_MAX = max;
  const { ctx, rec } = recordingCtx({ directory: repo });
  rec.repo = repo;
  rec.messages[SID] = messages;
  if (session) rec.sessions[SID] = session;
  for (const [id, msgs] of Object.entries(others)) rec.messages[id] = msgs;
  assert.equal(await call(pluginOf(await loadIndex(pkg)).setup, ctx), "ok");
  if (driven) assert.equal(await drive(rec), "ok");
  return rec;
}
const idle = (rec, extra = {}) => fire(rec, "session.experimental.idle", { sessionID: SID, background: [], ...extra });

function expectedReason(repo) {
  const inputs = JSON.parse(execFileSync("python3", [CLASSIFIER, "--inputs"],
                                         { input: JSON.stringify({ cwd: repo, max: "25" }) }));
  const out = JSON.parse(execFileSync("python3", [CLASSIFIER],
    { input: JSON.stringify({ state: inputs.state, last_text: "Task 1.1 is done.", count: 0, max: 25 }) }));
  assert.equal(out.decision, "block", "the fixture run is one the classifier continues");
  return out.reason;
}

describe("plan-continue", () => {
let saved;
beforeEach(() => { saved = Object.fromEntries(KEYS.map((k) => [k, process.env[k]])); });
afterEach(() => { for (const k of KEYS) { if (saved[k] === undefined) delete process.env[k]; else process.env[k] = saved[k]; } });

test("an in-flight run that records no stop: one idle admits one synthetic carrying the classifier's reason", async () => {
  const repo = repoAt("working");
  const rec = await plugin({ repo });
  assert.equal(await idle(rec), "ok");
  assert.equal(rec.synthetics.length, 1, "red if nothing is admitted");
  assert.equal(rec.synthetics[0].sessionID, SID);
  assert.equal(rec.synthetics[0].text, expectedReason(repo));
  assert.equal(rec.synthetics[0].metadata?.source, "plan-continue");
});

for (const how of ["blocked", "finished", "none"]) {
  test(`a ${how === "none" ? "repo with no run" : `${how} run`} admits nothing`, async () => {
    const rec = await plugin({ repo: repoAt(how) });
    assert.equal(await idle(rec), "ok");
    assert.equal(rec.synthetics.length, 0, "red if it admits");
  });
}

test("the session that finished the last sub-plan is sent on to the master's close-out, until its line stands", async () => {
  const repo = repoAt("none");
  const master = (line) => writeFileSync(join(repo, "m-master-plan.md"), "# Master Plan: m\n\n## Sub-plans\n\n### Sub-plan 1: s\n"
    + "- **Status:** [ ]\n- **Plan:** ./plan.md\n- **Depends on:** none\n**Gate:**\n- [ ] `true`\n\n" + line);
  writeFileSync(join(repo, "plan.md"), readFileSync(join(repo, "plan.md"), "utf8")
    .replace("# Plan\n", "# Project Plan: p\nMaster: ./m-master-plan.md\n").replace("[ ]", "[x]") + "\n**Completed:** 2026-12-01 — done\n");
  master("");
  state(repo, "init", 0, { plan: join(repo, "plan.md"), source: "test owner", scope: "plan" });
  const printed = state(repo, "finish", 1, { evidence: "test" });
  const messages = [said("Plan execution is complete.")];
  const rec = await plugin({ repo, on: null, driven: false, messages });
  assert.equal(await drive(rec, SID, `echo '{}' | python3 ${STATE} finish --repo . --expected-revision 1 --operation-id f1`, printed), "ok");
  assert.equal(await idle(rec), "ok");
  assert.equal(rec.synthetics.length, 1, "red if the run just ends");
  assert.match(rec.synthetics[0].text, /^master close-out owed: master-plans\.md step 5/);
  messages[0] = said("ACTION NEEDED: which tag?");
  assert.equal(await idle(rec), "ok");
  assert.equal(rec.synthetics.length, 1, "red if it talks over a question to the owner");
  messages[0] = said("The master is closed.");
  master("**Completed:** 2026-12-01 — sub-plans: 1\n");
  assert.equal(await idle(rec), "ok");
  assert.equal(rec.synthetics.length, 1, "red if a closed master is still owed");
});

test("on unless switched off: unset and 1 continue the run, 0 admits nothing", async () => {
  for (const on of [null, "1", ""]) {   // null: unset
    const repo = repoAt("working");
    const rec = await plugin({ repo, on });
    const reason = expectedReason(repo);
    assert.equal(await idle(rec), "ok");
    assert.deepEqual(rec.synthetics.map((m) => m.text), [reason], `red if ${on} admits nothing`);
  }
  for (const on of ["0", " 0 ", "off", "False"]) {
    const rec = await plugin({ repo: repoAt("working"), on });
    assert.equal(await idle(rec), "ok");
    assert.equal(rec.synthetics.length, 0, `red if it admits with ${on}`);
  }
});

test("unset: background work pending, a handoff, an owner decision or a finished run ends the turn", async () => {
  let rec = await plugin({ repo: repoAt("working"), on: null });
  assert.equal(await idle(rec, { background: [{ kind: "subagent" }] }), "ok");
  assert.equal(rec.synthetics.length, 0, "red if it talks over pending work");
  for (const how of ["blocked", "handoff", "finished"]) {
    rec = await plugin({ repo: repoAt(how), on: null });
    assert.equal(await idle(rec), "ok");
    assert.equal(rec.synthetics.length, 0, `red if a ${how} run is continued`);
  }
});

test("the cap: OPENCODE_PLAN_CONTINUE_MAX continuations, then nothing, and a restart keeps the count", async () => {
  const repo = repoAt("working");
  let rec = await plugin({ repo, max: "2" });
  for (let i = 0; i < 4; i++) assert.equal(await idle(rec), "ok");
  assert.equal(rec.synthetics.length, 2, "red if the cap does not hold");
  rec = await plugin({ repo, max: "2" });            // a server restart: a fresh plugin
  assert.equal(await idle(rec), "ok");
  assert.equal(rec.synthetics.length, 0, "red if a restart resets the count");
  assert.ok(existsSync(join(repo, ".claude")), "the count lives in the repo's .claude/");
});

test("the cap defaults to 25, as on Codex", async () => {
  const rec = await plugin({ repo: repoAt("working") });
  for (let i = 0; i < 27; i++) assert.equal(await idle(rec), "ok");
  assert.equal(rec.synthetics.length, 25);
});

test("an interrupted turn (Esc) admits nothing", async () => {
  const aborted = { type: "assistant", content: [], finish: "error", error: { type: "aborted", message: "Step interrupted" } };
  const rec = await plugin({ repo: repoAt("working"), messages: [said("working"), aborted] });
  assert.equal(await idle(rec), "ok");
  assert.equal(rec.synthetics.length, 0, "red if an interrupt is continued");
});

test("a child session, or a turn waiting on background work, admits nothing", async () => {
  const repo = repoAt("working");
  let rec = await plugin({ repo, session: { id: SID, parentID: "ses_parent", location: { directory: repo } } });
  assert.equal(await idle(rec), "ok");
  assert.equal(rec.synthetics.length, 0, "red if a subagent's session is continued");
  rec = await plugin({ repo });
  assert.equal(await idle(rec, { background: ["job_1"] }), "ok");
  assert.equal(rec.synthetics.length, 0, "red if a wait on background work is continued");
});

test("a missing or crashing classifier admits nothing, and the hook does not throw", async () => {
  const repo = repoAt("working");
  for (const hooks of [{}, { "plan_continue_classify.py": "raise SystemExit(3)\n" },
                       { "plan_continue_classify.py": "print('not json')\n" }]) {
    const rec = await plugin({ repo, pkg: makePackage({ hooks }) });
    assert.equal(await idle(rec), "ok", "red if the hook throws");
    assert.equal(rec.synthetics.length, 0, "red if it admits");
  }
});

test("only the session whose command wrote the run's state is continued: a side chat is not", async () => {
  const repo = repoAt("working");
  const rec = await plugin({ repo, driven: false, others: { ses_chat: [said("I'll look at that next.")] } });
  assert.equal(await fire(rec, "session.experimental.idle", { sessionID: "ses_chat", background: [] }), "ok");
  assert.equal(await idle(rec), "ok");
  assert.equal(rec.synthetics.length, 0, "red if a session that never wrote the run's state is continued");
  assert.equal(await drive(rec), "ok");
  assert.equal(await fire(rec, "session.experimental.idle", { sessionID: "ses_chat", background: [] }), "ok");
  assert.equal(rec.synthetics.length, 0, "red if the side chat is continued once another session drives");
  assert.equal(await idle(rec), "ok");
  assert.equal(rec.synthetics.length, 1, "red if the driving session is not continued");
  assert.equal(rec.synthetics[0].sessionID, SID);
});

test("a successor that accepts the handoff takes the run over, though the predecessor never idles again", async () => {
  const repo = repoAt("working");
  const rec = await plugin({ repo, others: { ses_next: [said("Task 1.1 is done.")] } });   // SID drove, then died
  const accept = `python3 /pkg/skills/executing-plans/scripts/handoff-envelope.py accept --root . --handoff-id h-0123456789abcdef0123`;
  assert.equal(await drive(rec, "ses_next", accept, `${repo}/.claude/handoffs/h-0123456789abcdef0123.accepted.json\n`), "ok");
  assert.equal(await fire(rec, "session.experimental.idle", { sessionID: "ses_next", background: [] }), "ok");
  assert.equal(rec.synthetics.length, 1, "red if a dead predecessor's record locks the successor out");
  assert.equal(rec.synthetics[0].sessionID, "ses_next");
  assert.equal(await idle(rec), "ok");
  assert.equal(rec.synthetics.length, 1, "red if the predecessor still drives");
});

test("an accept from another folder's handoff drives the run in --root, not the predecessor's", async () => {
  const from = repoAt("handoff");
  const repo = repoAt("working");
  const printed = `${from}/.claude/handoffs/h-0123456789abcdef0123.accepted.json\n`;
  for (const [root, known] of [[`'${repo}'`, true], ['"$DEST"', false], [".", false]]) {
    const rec = await plugin({ repo, driven: false });
    const accept = `cd /tmp && python3 /pkg/skills/executing-plans/scripts/handoff-envelope.py accept --root ${root} --handoff-root '${from}' --handoff-id h-0123456789abcdef0123; python3 run-card.py --root '${from}'`;
    assert.equal(await drive(rec, SID, accept, printed), "ok");
    assert.equal(existsSync(join(from, ".claude/opencode-plan-continue-driver.json")), false, "red if the predecessor's run gets the record");
    assert.equal(await idle(rec), "ok");
    assert.deepEqual(rec.synthetics.map((m) => m.text), known ? [expectedReason(repo)] : [], "red if a --root that is not known is guessed");
    rmSync(join(repo, ".claude/opencode-plan-continue-driver.json"), { force: true });
  }
});

test("an accept in a worktree, reached with cd, does not touch the run of the session's folder", async () => {
  const repo = repoAt("none");
  const wt = worktreeRun(repo);
  state(repo, "init", 0, { plan: join(repo, "plan.md"), source: "test owner", scope: "plan" });
  const rec = await plugin({ repo, driven: false });
  const accept = `cd '${wt}' && python3 /pkg/skills/executing-plans/scripts/handoff-envelope.py accept --root . --handoff-id h-0123456789abcdef0123`;
  assert.equal(await drive(rec, SID, accept, `${wt}/.claude/handoffs/h-0123456789abcdef0123.accepted.json\n`), "ok");
  assert.equal(existsSync(join(repo, ".claude/opencode-plan-continue-driver.json")), false, "red if the folder's run gets the record");
  assert.equal(await idle(rec), "ok");
  assert.deepEqual(rec.synthetics.map((m) => m.text), [expectedReason(wt)]);
});

test("a run in an unrelated repo is found by --repo", async () => {
  const repo = repoAt("none");
  const far = repoAt("working");
  for (const command of [TRANSITION.replace("--repo .", `--repo ${far}`), TRANSITION.replace("transition --repo .", `\\\n  transition --repo '${far}'`)]) {
    const rec = await plugin({ repo, driven: false });
    assert.equal(await drive(rec, SID, command, receipt(far)), "ok");
    assert.equal(await idle(rec), "ok");
    assert.deepEqual(rec.synthetics.map((m) => m.text), [expectedReason(far)], "red if --repo is not read");
  }
});

test("every kind of write makes the driver by what plan-state.py really prints, and show does not", async () => {
  const repo = repoAt("working");
  const more = { source: 'the owner said "go on"', scope: "plan", budget: 5 };
  const blocked = { disposition: "awaiting_owner_decision", prevented_operation: "x", evidence: "e", dependency: "owner", remaining_work: ["1.1"] };
  const driver = join(repo, ".claude/opencode-plan-continue-driver.json");
  let rev = 2;
  for (const [verb, payload] of [["transition", { phase: "task", stage: 1, task: "1.1", task_desc: "t" }], ["authorize", more],
                                 ["set-blocker", blocked], ["authorize", more]]) {
    rmSync(driver, { force: true });
    const rec = await plugin({ repo, driven: false });
    assert.equal(await drive(rec, SID, TRANSITION.replace(" transition ", ` ${verb} `), state(repo, verb, rev++, payload)), "ok");
    assert.equal(existsSync(driver), true, `red if ${verb}'s receipt is not read`);
  }
  rmSync(driver);
  const shown = execFileSync("python3", [STATE, "show", "--repo", repo], { encoding: "utf8" });
  assert.match(shown, /"operation": "transition"/, "show holds receipts, or this proves nothing");
  const rec = await plugin({ repo, driven: false });
  for (const [command, text] of [[`python3 ${STATE} show --repo . ; python3 ${STATE} set-blocker --help`, `${shown}usage: plan-state.py set-blocker\n`],
                                 [`${TRANSITION}; python3 ${STATE} show --repo .`, `{"message": "expected revision is stale", "status": "conflict"}\n${shown}`]]) {
    assert.equal(await drive(rec, SID, command, text), "ok");
    assert.equal(existsSync(driver), false, "red if a stored receipt that show prints makes a driver");
  }
});

test("after a restart a newer driver record that no longer holds is passed over", async () => {
  const repo = repoAt("none");
  const wt = worktreeRun(repo);
  state(repo, "init", 0, { plan: join(repo, "plan.md"), source: "test owner", scope: "plan" });
  const run = JSON.parse(readFileSync(join(repo, ".claude/plan-progress.json"), "utf8")).run_id;
  writeFileSync(join(repo, ".claude/opencode-plan-continue-driver.json"), JSON.stringify({ run, session: SID }));
  writeFileSync(join(wt, ".claude/opencode-plan-continue-driver.json"), JSON.stringify({ run: "an earlier run", session: SID }));
  const rec = await plugin({ repo, driven: false });
  assert.equal(await idle(rec), "ok");
  assert.deepEqual(rec.synthetics.map((m) => m.text), [expectedReason(repo)]);
});

test("a read-only or failed plan command, or another tool, does not make a session the driver", async () => {
  const repo = repoAt("working");
  const rec = await plugin({ repo, driven: false });
  const wrote = receipt(repo);
  for (const ev of [ran(`python3 ${STATE} show --repo .`, SID, "completed", wrote), ran(TRANSITION, SID, "error", wrote),
                    { ...ran(TRANSITION, SID, "completed", wrote), tool: "subagent" },
                    ran("echo plan-state.py is a file name; transition", SID, "completed", wrote),
                    // the words of a write, and no write: a search, a help text, a refusal
                    ran('grep -rn "plan-state.py transition" .', SID, "completed", "notes.md:3: plan-state.py transition"),
                    ran(`python3 ${STATE} transition --help`, SID, "completed", "usage: plan-state.py transition"),
                    ran(TRANSITION, SID, "completed", '{"message": "expected revision is stale", "status": "conflict"}'),
                    ran(TRANSITION, SID, "completed", wrote.replace(/"run_id": "[^"]+"/, '"run_id": "another"')),
                    ran('grep -rn "handoff-envelope.py accept" .', SID, "completed", "notes.md:4: accept")]) {
    assert.equal(await fire(rec, "tool.execute.after", ev), "ok");
    assert.equal(await idle(rec), "ok");
  }
  assert.equal(rec.synthetics.length, 0, "red if any of these makes the session the driver");
});

/** A linked worktree of `repo`, which has no run of its own, holding a run in flight. */
function worktreeRun(repo) {
  const git = (...a) => execFileSync("git", ["-C", repo, "-c", "user.name=t", "-c", "user.email=probe@invalid", ...a], { stdio: "ignore" });
  git("add", "-A"); git("commit", "-qm", "base");
  const wt = join(scratch("wt"), "w t");
  git("worktree", "add", "-q", "-b", "side", wt);
  state(wt, "init", 0, { plan: join(wt, "plan.md"), source: "test owner", scope: "plan" });
  state(wt, "transition", 1, { phase: "task", stage: 1, task: "1.1", task_desc: "t" });
  return wt;
}

test("a run in another worktree is continued, named by --repo or by its id, and after a server restart", async () => {
  for (const how of ["--repo", "id"]) {
    const repo = repoAt("none");
    const wt = worktreeRun(repo);
    const command = how === "--repo" ? TRANSITION.replace("--repo .", `--repo "${wt}"`) : TRANSITION.replace("--repo .", '--repo "$W"');
    let rec = await plugin({ repo, driven: false });
    assert.equal(await drive(rec, SID, command, receipt(wt)), "ok");
    assert.equal(await idle(rec), "ok");
    assert.deepEqual(rec.synthetics.map((m) => m.text), [expectedReason(wt)], `red if the run named by ${how} is not found`);
    rec = await plugin({ repo, driven: false });     // a server restart: nothing written since
    assert.equal(await idle(rec), "ok");
    assert.equal(rec.synthetics.length, 1, "red if the driver record in the worktree is not found again");
    assert.equal(await fire(rec, "session.experimental.idle", { sessionID: "ses_chat", background: [] }), "ok");
    assert.equal(rec.synthetics.length, 1, "red if a side chat is continued");
  }
});

test("driving a worktree's run does not make a session the driver of its own folder's run", async () => {
  const repo = repoAt("working");
  const wt = worktreeRun(repo);
  const rec = await plugin({ repo, driven: false });
  assert.equal(await drive(rec, SID, TRANSITION.replace("--repo .", `--repo '${wt}'`), receipt(wt)), "ok");
  assert.equal(await idle(rec), "ok");
  assert.deepEqual(rec.synthetics.map((m) => m.text), [expectedReason(wt)]);
});

test("an idle that reports no background list admits nothing", async () => {
  const rec = await plugin({ repo: repoAt("working") });
  assert.equal(await fire(rec, "session.experimental.idle", { sessionID: SID }), "ok");
  assert.equal(rec.synthetics.length, 0, "red if a missing background list counts as none pending");
});

test("a turn whose last message is not the assistant's (a newer user message) admits nothing", async () => {
  const user = { type: "user", text: "stop for now" };
  const rec = await plugin({ repo: repoAt("working"), messages: [said("working"), user] });
  assert.equal(await idle(rec), "ok");
  assert.equal(rec.synthetics.length, 0, "red if a turn the owner already answered is continued");
});

test("the owner writing while the classifier runs: nothing is admitted over the newer message", async () => {
  const rec = await plugin({ repo: repoAt("working") });
  const turn = said("Task 1.1 is done.");
  let reads = 0;
  Object.defineProperty(rec.messages, SID, { get: () => (++reads === 1 ? [turn] : [turn, { type: "user", text: "wait" }]) });
  assert.equal(await idle(rec), "ok");
  assert.ok(reads >= 2, "the hook reads the session again before admitting");
  assert.equal(rec.synthetics.length, 0, "red if a turn the owner answered meanwhile is continued");
});

test("a count that cannot be stored admits nothing (no loop guard)", async () => {
  const repo = repoAt("working");
  const rec = await plugin({ repo });
  chmodSync(join(repo, ".claude"), 0o500);
  try {
    assert.equal(await idle(rec), "ok");
    assert.equal(rec.synthetics.length, 0, "red if it admits without a stored count");
  } finally {
    chmodSync(join(repo, ".claude"), 0o700);
  }
});

test("a synthetic call that throws is swallowed", async () => {
  const rec = await plugin({ repo: repoAt("working") });
  rec.synthetics.push = () => { throw new Error("server gone"); };
  assert.equal(await idle(rec), "ok", "red if the hook throws");
});
});
