// The TUI part: progress-lines.ts, which tui.tsx draws in session.composer.top, and the
// manifest entry OpenCode loads it by. Driven on the shipped package (a fresh build when
// run from the sources), against that package's own renderer.
import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { SHIPPED, scratch } from "./helpers.mjs";

const lines = await import(pathToFileURL(join(SHIPPED, "src", "progress-lines.ts")).href);

const PLAN = `# Project Plan: TUI

## Stage 1: Bar

**Goal:** draw the bar.

### Task 1.1: First
- **Status:** [x]
- **Depends on:** none
- **Blocks:** Task 1.2
- **Dispatch:** NO
- **Test:** \`true\`

### Task 1.2: Second
- **Status:** [ ]
- **Depends on:** Task 1.1
- **Blocks:** none
- **Dispatch:** NO
- **Test:** \`true\`

### Stage 1 Gate
- [ ] \`true\`
`;

function git(cwd, ...args) {
  execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@invalid", "-c", "core.hooksPath=/dev/null", ...args],
               { cwd, stdio: "ignore" });
}

function repoWithRun() {
  const repo = scratch("tui-repo");
  execFileSync("git", ["init", "-q", "--template=", "-b", "run", repo]);
  mkdirSync(join(repo, "docs", "plans"), { recursive: true });
  writeFileSync(join(repo, "docs", "plans", "2026-12-11-tui-plan.md"), PLAN);
  git(repo, "add", "-A");
  git(repo, "commit", "-q", "-m", "plan");
  const ps = join(SHIPPED, "skills", "executing-plans", "scripts", "plan-state.py");
  const steps = [
    ["init", 0, { plan: "docs/plans/2026-12-11-tui-plan.md", source: "test", scope: "plan" }],
    ["transition", 1, { phase: "task", stage: 1, task: "1.2", task_desc: "Second" }],
  ];
  for (const [op, rev, payload] of steps) {
    execFileSync("python3", [ps, op, "--repo", repo, "--expected-revision", String(rev), "--operation-id", op],
                 { input: JSON.stringify(payload), stdio: ["pipe", "ignore", "pipe"] });
  }
  return repo;
}

test("progress lines: a run becomes one line with its counts", async () => {
  const got = await lines.readProgress(repoWithRun(), SHIPPED, 10000);
  assert.equal(got.length, 1, `lines: ${JSON.stringify(got)}`);
  assert.match(got[0], /▐█{10}░{10}▌ 1\/2 \(50%\)/);
  assert.match(got[0], /T1\.2 Second/);
  const two = lines.progressLines({ groups: [{ name: "a", done: 3, total: 4 }, { name: "b", done: 0, total: 2 }] });
  assert.deepEqual(two.map((l) => l.match(/\d+\/\d+ \(\d+%\)/)[0]), ["3/4 (75%)", "0/2 (0%)"]);
});

test("progress lines: no plan gives no lines", async () => {
  const empty = scratch("tui-empty");
  execFileSync("git", ["init", "-q", "--template=", empty]);
  assert.deepEqual(await lines.readProgress(empty, SHIPPED, 10000), []);
  assert.deepEqual(lines.progressLines("not json"), []);
  assert.deepEqual(lines.progressLines({ groups: [] }), []);
  // A plan whose counts disagree draws a full bar rather than throwing in the TUI.
  assert.match(lines.progressLines({ groups: [{ name: "x", done: 5, total: 2 }] })[0], /▐█{20}▌/);
  // A renderer that is missing (or fails) gives no lines rather than an error.
  assert.deepEqual(await lines.readProgress(empty, scratch("no-renderer"), 10000), []);
});

// What the shipped renderer prints for `repo`: the text a status line shows, colour codes
// removed, and the --json document the TUI reads.
function rendered(repo) {
  const py = join(SHIPPED, "skills", "executing-plans", "scripts", "plan-progress.py");
  const run = (args) => execFileSync("python3", [py, ...args],
    { cwd: repo, input: JSON.stringify({ cwd: repo }), encoding: "utf8" });
  return { text: run([]).replace(/\x1b\[[0-9;]*m/g, "").split("\n").filter(Boolean), doc: JSON.parse(run(["--json"])) };
}

// A master with two sub-plans, the second one running: the rows a status line stacks.
function repoWithMaster() {
  const repo = scratch("tui-master");
  execFileSync("git", ["init", "-q", "--template=", "-b", "run", repo]);
  const plans = join(repo, "docs", "plans");
  mkdirSync(plans, { recursive: true });
  // Each sub-plan has one task done of two: a plan with nothing done yet draws no row.
  const sub = (n) => PLAN.replace("# Project Plan: TUI",
    `# Project Plan: Part ${n}\n\nMaster: [2026-12-11-tui-master-plan.md](2026-12-11-tui-master-plan.md)`);
  writeFileSync(join(plans, "2026-12-11-tui-master-plan.md"), `# Master Plan: TUI

## Sub-plans

### Sub-plan 1: First part
- **Plan:** [2026-12-11-tui-sub-01-first-plan.md](2026-12-11-tui-sub-01-first-plan.md)
- **Status:** [ ]
- **Depends on:** none
- **Gate:** \`true\`

### Sub-plan 2: Second part
- **Plan:** [2026-12-11-tui-sub-02-second-plan.md](2026-12-11-tui-sub-02-second-plan.md)
- **Status:** [ ]
- **Depends on:** Sub-plan 1
- **Gate:** \`true\`
`);
  writeFileSync(join(plans, "2026-12-11-tui-sub-01-first-plan.md"), sub(1));
  writeFileSync(join(plans, "2026-12-11-tui-sub-02-second-plan.md"), sub(2));
  git(repo, "add", "-A");
  git(repo, "commit", "-q", "-m", "plans");
  const ps = join(SHIPPED, "skills", "executing-plans", "scripts", "plan-state.py");
  const steps = [
    ["init", 0, { plan: "docs/plans/2026-12-11-tui-sub-02-second-plan.md", source: "test", scope: "plan" }],
    ["transition", 1, { phase: "task", stage: 1, task: "1.2", task_desc: "Second" }],
  ];
  for (const [op, rev, payload] of steps) {
    execFileSync("python3", [ps, op, "--repo", repo, "--expected-revision", String(rev), "--operation-id", op],
                 { input: JSON.stringify(payload), stdio: ["pipe", "ignore", "pipe"] });
  }
  return repo;
}

test("progress rows: each row is the status line's own text, tree glyphs and name column included", () => {
  const { text, doc } = rendered(repoWithMaster());
  assert.equal(text.length, 3, text.join("\n"));
  // The rows are the renderer's text lines, character for character.
  assert.deepEqual(lines.progressLines(doc), text);
  assert.deepEqual(lines.progressLines(doc, 200), text);
  // A master above its sub-plans, the last one under └─, every bar 20 cells on one column.
  assert.match(text[0], /^⚙ \S*master/);
  assert.match(text[1], /^├─ ⚙ /);
  assert.match(text[2], /^└─ ⚙ /);
  const at = text.map((l) => [...l].indexOf("▐"));
  assert.equal(new Set(at).size, 1, `bars start at ${at}`);
  for (const l of text) assert.match(l, /▐[█░]{20}▌/);
});

test("progress rows: the pieces keep the renderer's colours", () => {
  const { doc } = rendered(repoWithMaster());
  const rows = lines.progressRows(doc);
  const palette = doc.palette;
  // The running plan's name is cyan, the fill OpenCode's own orange, the tree glyph and the empty cells dim.
  const running = rows[2];
  assert.deepEqual(running[0], { text: "└─ ", dim: true });
  assert.equal(running[1].color, palette.cyan);
  assert.ok(running[1].text.startsWith("⚙ "), JSON.stringify(running[1]));
  const fill = running.find((s) => /^█+$/.test(s.text));
  assert.equal(fill.color, "#c8590f");
  assert.ok(running.find((s) => /^░+▌$/.test(s.text)).dim);
  // A plan nobody is running has a dim name and no colour.
  assert.deepEqual({ dim: rows[0][0].dim, color: rows[0][0].color }, { dim: true, color: undefined });
  // A colour that is not #rrggbb, and a control character, never reach a span.
  const odd = lines.progressRows({ groups: [{ line_spans: [{ text: "a\u001b[31mb", color: "red; x", dim: "yes" }] }] });
  assert.deepEqual(odd, [[{ text: "a[31mb" }]]);
});

const WIDE = { groups: [{ name: "plan", done: 3, total: 8, tail: "▶ T2.1 Parse the config" }] };
const cells = (s) => [...s].length;

test("progress lines: a width never stretches the bar", () => {
  const free = lines.progressLines(WIDE)[0];
  assert.equal(free, "⚙ plan ▐████████░░░░░░░░░░░░▌ 3/8 (37%) ▶ T2.1 Parse the config");
  for (const w of [cells(free), 100, 400]) assert.equal(lines.progressLines(WIDE, w)[0], free);
  // No width, or a width that is not a number, cuts nothing.
  assert.equal(lines.progressLines(WIDE, NaN)[0], free);
  assert.equal(lines.progressLines(WIDE, 0)[0], free);
});

test("progress lines: a line longer than the width is cut to it and ends with …", () => {
  const free = lines.progressLines(WIDE)[0];
  for (const w of [cells(free) - 1, 40, 30, 12, 3]) {
    const [l] = lines.progressLines(WIDE, w);
    assert.equal(cells(l), w, l);
    assert.ok(l.endsWith("…"), l);
    assert.ok(free.startsWith(l.slice(0, -1)), l);
  }
  // Cut at the end of a piece, the row still says it was cut, and keeps its colours.
  const spans = { groups: [{ line_spans: [{ text: "abcd", color: "#008c2f" }, { text: "efgh", dim: true }] }] };
  assert.deepEqual(lines.progressRows(spans, 4), [[{ text: "abc…", color: "#008c2f" }]]);
  assert.deepEqual(lines.progressRows(spans, 6), [[{ text: "abcd", color: "#008c2f" }, { text: "e…", dim: true }]]);
  assert.deepEqual(lines.progressRows(spans, 8), [[{ text: "abcd", color: "#008c2f" }, { text: "efgh", dim: true }]]);
});

test("the [ Plan ] button: from 24 columns, and never before the bar is measured", () => {
  assert.equal(lines.BUTTON, "[ Plan ]");
  for (const w of [undefined, NaN, 0, 12, 23]) assert.equal(lines.buttonFits(w), false, `${w}`);
  for (const w of [24, 100, 400]) assert.equal(lines.buttonFits(w), true, `${w}`);
});

test("the first row alone is cut to leave the button its place", () => {
  const two = { groups: [...WIDE.groups, ...WIDE.groups] };
  const room = cells(lines.BUTTON) + 1;   // and the space before it
  const text = (rows) => rows.map((r) => r.map((s) => s.text).join(""));
  const free = lines.progressLines(WIDE)[0];
  for (const w of [24, 40, cells(free), cells(free) + room - 1]) {
    const [first, second] = text(lines.progressRows(two, w, true));
    assert.equal(cells(first), w - room, first);
    assert.ok(first.endsWith("…"), first);
    assert.equal(second, lines.progressLines(two, w)[1]);
  }
  // With room for both, or with no button, nothing more is cut.
  assert.deepEqual(text(lines.progressRows(two, cells(free) + room, true)), [free, free]);
  assert.deepEqual(text(lines.progressRows(two, 40)), lines.progressLines(two, 40));
});

test("progress lines: wide characters take two cells each", () => {
  // CJK ideographs and emoji are drawn two cells wide; a cut line never overruns the width.
  const wide = (s) => [...s].reduce((n, c) => n + (/[\u4e00-\u9fff]|\p{Emoji_Presentation}/u.test(c) ? 2 : 1), 0);
  const doc = { groups: [{ name: "计划", done: 1, total: 2, tail: "▶ T1.1 写代码 🚀" }] };
  const free = lines.progressLines(doc)[0];
  for (const w of [wide(free) - 1, 39, 30]) {
    const [l] = lines.progressLines(doc, w);
    assert.ok(wide(l) <= w && wide(l) >= w - 1, `${w}: ${l}`);
    assert.ok(l.endsWith("…"), l);
  }
  // At 49 cells the two-cell 🚀 does not fit beside "…": the cut falls before it.
  assert.match(lines.progressLines(doc, wide(free) - 1)[0], /写代码 …$/);
});

test("package exports ./tui", () => {
  const manifest = JSON.parse(readFileSync(join(SHIPPED, "package.json"), "utf8"));
  assert.equal(manifest.exports["./tui"], "./src/tui.tsx");
  assert.ok(existsSync(join(SHIPPED, "src", "tui.tsx")));
  const tui = readFileSync(join(SHIPPED, "src", "tui.tsx"), "utf8");
  assert.match(tui, /from "@opencode\/plugin\/tui"/);
  assert.match(tui, /append: SLOT/);
  assert.match(tui, /const SLOT = "session\.composer\.top"/);
  // No rows, no node: read from the source, since Node cannot render the slot.
  assert.match(tui, /<Show when=\{rows\(\)\.length > 0\}>/);
  // The slot's measured width only cuts a longer line: the rows come from progressRows.
  assert.match(tui, /<box width="100%" flexDirection="column" onSizeChange=\{function \(this: any\) \{\s*setWidth\(this\.width\);?\s*\}\}>/);
  assert.match(tui, /progressRows\(doc\(\), width\(\), button\(\)\)/);
  // The button needs a panel to open, and runs the command itself.
  assert.match(tui, /panelSupported\(context\) && buttonFits\(width\(\)\)/);
  assert.match(tui, /keymap\.dispatch\?\.\(COMMAND\)/);
  // Each piece is a span in its own colour, one <text> per row.
  assert.match(tui, /<span style=\{styleOf\(s\)\}>\{s\.text\}<\/span>/);
});
