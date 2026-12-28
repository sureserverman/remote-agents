// The plan panel: pane-lines.ts, which tui.tsx draws in session.panel. Driven on the
// shipped package (a fresh build when run from the sources), over what that package's own
// renderer prints for a scratch run.
import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { SHIPPED, scratch } from "./helpers.mjs";

const pane = await import(pathToFileURL(join(SHIPPED, "src", "pane-lines.ts")).href);
const text = (rows) => rows.map((r) => r.map((s) => s.text).join(""));

const task = (id, title, mark) => `### Task ${id}: ${title}
- **Status:** [${mark}]
- **Depends on:** none
- **Blocks:** none
- **Dispatch:** NO
- **Test:** \`true\`
`;
const PLAN = (title, master = "") => `# Project Plan: ${title}
${master}
## Stage 1: Draw

**Goal:** draw.

${task("1.1", "First", "x")}
${task("1.2", "Second", "~")}
${task("1.3", "Third", " ")}
${task("1.4", "Fourth", " ")}
### Stage 1 Gate
- [x] \`true\`
- [ ] \`true\`

## Stage 2: Ship

**Goal:** ship.

${task("2.1", "Last", " ")}
### Stage 2 Gate
- [ ] \`true\`
`;

// The --json document the shipped renderer prints for a repo holding `files`, with a run
// of `plan` on Task 1.4 when one is named.
function docOf(files, plan) {
  const repo = scratch("pane-repo");
  execFileSync("git", ["init", "-q", "--template=", "-b", "run", repo]);
  mkdirSync(join(repo, "docs", "plans"), { recursive: true });
  for (const [name, body] of Object.entries(files)) writeFileSync(join(repo, "docs", "plans", name), body);
  const git = (...a) => execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@invalid",
    "-c", "core.hooksPath=/dev/null", ...a], { cwd: repo, stdio: "ignore" });
  git("add", "-A");
  git("commit", "-q", "--allow-empty", "-m", "plans");
  const scripts = join(SHIPPED, "skills", "executing-plans", "scripts");
  if (plan) {
    [["init", { plan: `docs/plans/${plan}`, source: "test", scope: "plan" }],
     ["transition", { phase: "task", stage: 1, task: "1.4", task_desc: "Fourth" }]].forEach(([op, payload], rev) =>
      execFileSync("python3", [join(scripts, "plan-state.py"), op, "--repo", repo, "--expected-revision", String(rev),
                               "--operation-id", op], { input: JSON.stringify(payload), stdio: ["pipe", "ignore", "pipe"] }));
  }
  return JSON.parse(execFileSync("python3", [join(scripts, "plan-progress.py"), "--json"],
    { cwd: repo, input: JSON.stringify({ cwd: repo }), encoding: "utf8" }));
}

const single = docOf({ "2026-12-28-pane-plan.md": PLAN("Pane") }, "2026-12-28-pane-plan.md");

test("pane rows: every stage with its gate count, every task with its mark", () => {
  const got = text(pane.paneRows(single));
  assert.match(got[0], /^⚙ \S*pane ▐/);
  const at = got.indexOf("Stage 1 · gate 1/2 — Draw");
  assert.ok(at > 0, got.join("\n"));
  assert.deepEqual(got.slice(at + 1, at + 5), ["  ✔ 1.1 First", "  ◐ 1.2 Second", "  ○ 1.3 Third", "▶ ○ 1.4 Fourth"]);
  assert.ok(got.includes("Stage 2 · gate 0/1 — Ship"), got.join("\n"));
  assert.ok(got.includes("  ○ 2.1 Last"), got.join("\n"));
  // The run is on 1.4 while 1.3 is the first open task: only 1.4 is marked.
  assert.deepEqual(got.filter((l) => l.startsWith("▶")), ["▶ ○ 1.4 Fourth"]);
  // A done task is dim, an open one is not.
  const rows = pane.paneRows(single);
  const row = (id) => rows.find((r) => r.map((s) => s.text).join("").includes(` ${id} `) && !r[0].text.startsWith("⚙"));
  assert.ok(row("1.1").every((s) => s.dim), JSON.stringify(row("1.1")));
  assert.ok(row("1.3").every((s) => !s.dim), JSON.stringify(row("1.3")));
});

test("pane rows: a plan nobody is running draws its tasks and no marker", () => {
  const got = text(pane.paneRows(docOf({ "2026-12-28-pane-plan.md": PLAN("Pane") })));
  assert.ok(got.includes("  ○ 1.4 Fourth"), got.join("\n"));
  assert.deepEqual(got.filter((l) => l.startsWith("▶")), []);
});

test("pane rows: a master draws one row per register entry", () => {
  const entry = (n, title, file, mark) => `### Sub-plan ${n}: ${title}
- **Plan:** [${file}](${file})
- **Status:** [${mark}]
- **Depends on:** none
- **Gate:** \`true\`
`;
  const back = "\nMaster: [2026-12-28-all-master-plan.md](2026-12-28-all-master-plan.md)\n";
  const files = {
    "2026-12-28-all-master-plan.md": `# Master Plan: All\n\n## Sub-plans\n\n`
      + entry(1, "Done part", "2026-12-28-all-sub-01-done-plan.md", "x")
      + entry(2, "Running part", "2026-12-28-all-sub-02-running-plan.md", " ")
      + entry(3, "Unwritten part", "2026-12-28-all-sub-03-unwritten-plan.md", " "),
    "2026-12-28-all-sub-01-done-plan.md": PLAN("Done", back).replace(/\[[ ~]\]/g, "[x]") + "\n**Completed:** 2026-12-28\n",
    "2026-12-28-all-sub-02-running-plan.md": PLAN("Running", back),
  };
  const check = (doc) => {
    const got = text(pane.paneRows(doc));
    const at = got.indexOf("Sub-plans 1/3 done");
    assert.ok(at > 0, got.join("\n"));
    assert.deepEqual(got.slice(at + 1, at + 4),
      ["  ✔ 1 Done part  5/5", "  ○ 2 Running part  1/5", "  ○ 3 Unwritten part  plan not found"]);
    assert.equal(got[at + 4], " ", "three entries, three rows");
    return got;
  };
  // Pinned on the sub-plan, the register above it is its master's; the stages are its own.
  const running = check(docOf(files, "2026-12-28-all-sub-02-running-plan.md"));
  assert.ok(running.includes("▶ ○ 1.4 Fourth"), running.join("\n"));
  // With no run, the master's row is the first: its sub-plan in flight still draws its tasks.
  const between = check(docOf(files));
  assert.ok(between.includes("  ○ 1.4 Fourth"), between.join("\n"));
});

test("pane rows: nothing in flight, and a document that is no document", () => {
  assert.deepEqual(text(pane.paneRows(docOf({}))), ["No plan in flight"]);
  assert.deepEqual(text(pane.paneRows({ groups: [] })), ["No plan in flight"]);
  // The renderer has not answered: that is not "no plan".
  for (const none of [null, undefined, "not json", 7]) {
    assert.deepEqual(text(pane.paneRows(none)), ["The plan could not be read yet"]);
  }
  // A breakdown of another shape costs its own rows, never the pane.
  for (const detail of [null, 3, { stages: 3, subplans: "x" }, { stages: [null, { number: 1, tasks: [null, 4] }] }]) {
    assert.ok(pane.paneRows({ groups: [{ id: "a", name: "a", role: "pinned" }], details: { a: detail } }).length > 0);
  }
});

test("pane rows: a long row is cut, and no control character is drawn", () => {
  const cells = (s) => [...s].length;
  for (const w of [12, 24]) {
    const got = text(pane.paneRows(single, w));
    assert.ok(got.every((l) => cells(l) <= w), got.join("\n"));
    const head = got.find((l) => l.startsWith("Stage 1"));
    assert.equal(head.endsWith("…"), w === 12 || cells("Stage 1 · gate 1/2 — Draw") > w, head);
  }
  const odd = { groups: [{ id: "a", name: "a", role: "pinned", phase: "task", task: "1.1" }],
    details: { a: { stages: [{ number: 1, name: "S\u001b[2J", gate_checked: 0, gate_total: 0,
      tasks: [{ id: "1.1", title: "ti\u001b]0;x\u0007tle\u202e\u009b", status: "open" }] }] } } };
  const got = text(pane.paneRows(odd)).join("\n");
  assert.doesNotMatch(got.replaceAll("\n", ""), /[\p{Cc}\p{Cf}\p{Cs}]/u);
  assert.match(got, /▶ ○ 1\.1 ti\]0;xtle/);
});

test("panelSupported: only a host that can open a panel", () => {
  assert.equal(pane.panelSupported({ ui: { panel: { open: () => true } } }), true);
  for (const old of [undefined, {}, { ui: {} }, { ui: { panel: {} } }]) assert.equal(pane.panelSupported(old), false);
});

test("a stage name longer than the panel leaves its gate count in view", () => {
  const doc = { groups: [{ id: "a", role: "pinned", line_spans: [{ text: "a" }] }],
    details: { a: { stages: [{ number: 1, name: "long ".repeat(40), gate_checked: 0, gate_total: 3, tasks: [] }] } } };
  const got = text(pane.paneRows(doc, 60));
  assert.ok(got.some((l) => l.startsWith("Stage 1 · gate 0/3 — long")), got.join("\n"));
});
