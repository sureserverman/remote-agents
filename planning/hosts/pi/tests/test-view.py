#!/usr/bin/env python3
"""Progress widget, plan-view overlay and utility-command suite for Pi.

    python3 hosts/pi/tests/test-view.py

Checks the built extension's in-editor progress widget and commands:
  - row snapshots track 0/2, 1/2, 2/2, partial and blocked states; master and
    sub-plan rows, pinned/worktree selection, finished/no-run silence, palette
    colors, text fallback and width rules all come from plan-progress.py --json;
  - in fullscreen mode the first row ends in [ Plan ], whose own cells answer a
    left click by opening or closing the view; nothing else on the bar does;
  - the TUI widget redraws on tool results and a bounded poll, truncates to the
    terminal width, retains the built-in footer and other widgets, clears only
    its own key on reload/shutdown and releases its timers; RPC and print/json
    receive plain text with no terminal escapes;
  - /plan-view opens a keyboard-navigable custom overlay (or emits the text
    equivalent headlessly) and /backlog, /decisions, /project-maturity route to
    their bundled skills without shadowing user commands; conflicts fall back
    to a unique name and are reported visibly;
  - absent UI, missing/unreadable/malformed/symlinked settings and slow
    resolvers preserve unrelated values and fail safely.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve()
REPO = next(d for d in HERE.parents if (d / "build" / "build.py").is_file())
OUT = REPO / "packages" / "pi"
VIEW = OUT / "src" / "view.ts"
PLAN_STATE = OUT / "skills" / "executing-plans" / "scripts" / "plan-state.py"
FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


def git(repo, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


def ps(repo, op, rev, opid, payload):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    r = subprocess.run([sys.executable, "-B", str(PLAN_STATE), op, "--repo", str(repo),
                        "--expected-revision", str(rev), "--operation-id", opid],
                       input=json.dumps(payload), capture_output=True, text=True, env=env,
                       timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f"plan-state {op} failed: {r.stdout}{r.stderr}")
    return json.loads(r.stdout)


def make_repo(root, name="plan", tasks=("open", "open"), master=False, branch="run",
              completed=False):
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--template=", "-b", branch, str(root)], check=True)
    git(root, "commit", "-q", "--allow-empty", "-m", "base")
    marks = {"open": " ", "done": "x", "blocked": "~"}
    body = f"# Project Plan: {name}\n"
    if master:
        body += "Master: ./2026-08-01-master-plan.md\n"
    body += f"\n## Stage 1: Work\n"
    for i, state in enumerate(tasks, 1):
        body += f"### Task 1.{i}: task{i}\n- **Status:** [{marks[state]}]\n"
    body += "\n### Stage 1 Gate\n- [x] `true`\n"
    if completed:
        body += "\n**Completed:** 2026-12-26 — test\n"
    if master:
        plans = root / "docs" / "plans"
        plans.mkdir(parents=True)
        sub_name = "2026-08-02-alpha-sub-01-foundation-plan.md"
        (plans / "2026-08-01-alpha-master-plan.md").write_text(
            "# Master Plan: M\n\n## Sub-plans\n\n### Sub-plan 1: sub\n"
            "- **Status:** [ ]\n- **Plan:** ./" + sub_name + "\n"
            "- **Depends on:** none\n**Gate:**\n- [ ] `true`\n")
        plan = plans / sub_name
        sub_body = body.replace("Master: ./2026-08-01-master-plan.md",
                                "Master: ./2026-08-01-alpha-master-plan.md")
        sub_body = sub_body.replace("# Project Plan: " + name + "\n",
                                    "# Project Plan: sub\nDate: 2026-08-02\n")
        plan.write_text(sub_body)
        plan_field = "docs/plans/" + sub_name
    else:
        plan = root / f"{name}.md"
        plan.write_text(body)
        plan_field = f"{name}.md"
    ps(root, "init", 0, "init-1", {"plan": plan_field, "source": "test", "scope": "plan"})
    ps(root, "transition", 1, "tr-1", {"phase": "task", "stage": 1, "task": "1.1",
                                       "task_desc": "task1"})
    if completed:
        ps(root, "finish", 2, "fin-1", {"evidence": "closed"})
    return root, plan


def main():
    check("built Pi view helper exists", VIEW.is_file(), str(VIEW))
    if not VIEW.is_file():
        return 1
    index_text = (OUT / "src" / "index.ts").read_text(encoding="utf-8")
    view_text = VIEW.read_text(encoding="utf-8")
    check("extension wires the progress view into session lifecycle",
          "createViewRuntime" in index_text and "installViewCommands" in index_text
          and "view.start" in index_text and "view.stop" in index_text
          and "setWidget" in view_text and "plan-view" in view_text)

    readme = (OUT / "README.md").read_text(encoding="utf-8")
    check("README documents the progress widget and plan-view/utility routes",
          "setWidget" in readme or "widget above the editor" in readme.lower()
          and "/plan-view" in readme and "/backlog" in readme
          and "/decisions" in readme and "/project-maturity" in readme,
          readme[:200])
    progress_doc = (OUT / "skills" / "executing-plans" / "references"
                    / "progress-state-file.md").read_text(encoding="utf-8")
    check("progress-state-file replaces the Stage 1 no-widget note",
          "ships no Pi progress widget" not in progress_doc
          and "setWidget" in progress_doc and "/plan-view" in progress_doc)
    if not shutil.which("node"):
        print("SKIP  node unavailable — view harness not run")
        print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
        return 1 if FAILS else 0

    with tempfile.TemporaryDirectory(prefix="pi-view-suite-") as t:
        t = Path(t)
        fixtures = {}
        # 0/2, 1/2, 2/2 snapshots.
        for tick in (0, 1, 2):
            tasks = tuple("done" if i < tick else "open" for i in range(2))
            repo, _ = make_repo(t / f"snap-{tick}", name=f"snap{tick}", tasks=tasks)
            fixtures[f"snap{tick}"] = str(repo)
        # partial task counts toward total, not done.
        partial, _ = make_repo(t / "partial", name="partialplan",
                               tasks=("blocked", "open"))
        fixtures["partial"] = str(partial)
        # blocked run.
        blocked, _ = make_repo(t / "blocked", name="blockedplan")
        ps(blocked, "set-blocker", 2, "bl-1", {
            "disposition": "awaiting_owner_decision", "prevented_operation": "next task",
            "evidence": "needs owner", "dependency": "answer", "remaining_work": ["1.2"]})
        fixtures["blocked"] = str(blocked)
        # master + sub-plan.
        master, _ = make_repo(t / "master", name="masterplan", master=True)
        fixtures["master"] = str(master)
        # finished run -> no bars.
        finished, _ = make_repo(t / "finished", name="finished", tasks=("done", "done"),
                                completed=True)
        fixtures["finished"] = str(finished)
        # other-worktree selection.
        main_repo, _ = make_repo(t / "mainwt", name="alpha")
        wt = t / "betawt"
        git(main_repo, "worktree", "add", "-q", "-b", "beta", str(wt))
        (wt / "beta.md").write_text(
            "# Project Plan: beta\n\n## Stage 1: Work\n### Task 1.1: beta task\n"
            "- **Status:** [ ]\n")
        ps(wt, "init", 0, "init-1", {"plan": "beta.md", "source": "test", "scope": "plan"})
        ps(wt, "transition", 1, "tr-1", {"phase": "task", "stage": 1, "task": "1.1",
                                        "task_desc": "beta task"})
        fixtures["mainwt"] = str(main_repo)
        fixtures["betawt"] = str(wt)
        # no run repo.
        no_run = t / "no-run"
        no_run.mkdir()
        subprocess.run(["git", "init", "-q", "--template=", "-b", "run", str(no_run)],
                       check=True)
        git(no_run, "commit", "-q", "--allow-empty", "-m", "base")
        fixtures["no_run"] = str(no_run)
        # wide-name repo for truncation.
        wide, _ = make_repo(t / "wide", name="计划-😀-wide-name")
        fixtures["wide"] = str(wide)
        # slow resolver config.
        slow_cfg = t / "slow-resolver.yaml"
        slow_cfg.write_text("records_resolver:\n  - python3\n  - -c\n"
                            "  - 'import time; time.sleep(30)'\n")
        fixtures["slow_config"] = str(slow_cfg)
        # settings variants: extension must not write or drop unrelated values.
        settings_dir = t / "settings"
        settings_dir.mkdir()
        settings = {}
        (settings_dir / "existing.json").write_text(json.dumps({"unrelated": [1, 2],
                                                               "theme": "dark"}))
        settings["existing"] = str(settings_dir / "existing.json")
        settings["missing"] = str(settings_dir / "missing.json")
        (settings_dir / "malformed.json").write_text("{not json")
        settings["malformed"] = str(settings_dir / "malformed.json")
        (settings_dir / "target.json").write_text(json.dumps({"keepMe": 7}))
        settings["target"] = str(settings_dir / "target.json")
        (settings_dir / "linked.json").symlink_to(settings_dir / "target.json")
        settings["symlink"] = str(settings_dir / "linked.json")
        settings["unreadable"] = str(settings_dir / "unreadable.json")
        (settings_dir / "unreadable.json").write_text(json.dumps({"keep": 1}))
        if os.geteuid() != 0:
            (settings_dir / "unreadable.json").chmod(0)
        fixtures["settings"] = settings

        payload_file = t / "fixtures.json"
        payload_file.write_text(json.dumps(fixtures))
        result_file = t / "results.json"
        node_script = t / "harness.mjs"
        node_script.write_text(NODE_HARNESS, encoding="utf-8")
        # Copy the built package beside the harness; typebox is optional (no Pi install
        # on clean machines skips only the extension-factory half of the harness).
        shutil.copytree(OUT, t, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (t / "node_modules").mkdir(exist_ok=True)
        pkg = installed_pi_package()
        typebox = pkg / "node_modules" / "typebox" if pkg else None
        has_typebox = bool(typebox is not None and typebox.is_dir())
        if has_typebox:
            os.symlink(typebox.resolve(), t / "node_modules" / "typebox")
        else:
            print("SKIP  installed Pi typebox unavailable — extension-factory checks skipped")
        env = {**os.environ, "FIXTURES": str(payload_file),
               "RESULT_FILE": str(result_file), "PACKAGE_ROOT": str(OUT.resolve()),
               "HARNESS_ROOT": str(t), "TMPDIR": str(t / "tmp"),
               "HAS_TYPEBOX": "1" if has_typebox else "0"}
        (t / "tmp").mkdir(exist_ok=True)
        r = subprocess.run(["node", str(node_script)],
                           cwd=str(t), env=env, capture_output=True, text=True, timeout=180)
        if not result_file.is_file():
            check("view node harness produced results", False,
                  f"exit {r.returncode}: {(r.stderr or r.stdout)[-1500:]}")
            return 1
        rows = json.loads(result_file.read_text(encoding="utf-8"))
        for row in rows:
            if row.get("skip"):
                print(f"SKIP  {row.get('name', '?')} — {row.get('detail', '')}")
                continue
            check(row.get("name", "?"), row.get("ok") is True, row.get("detail", ""))
        if r.returncode != 0:
            print(r.stderr[-1000:])

        # Settings files keep their bytes / unrelated values after extension load.
        existing = Path(fixtures["settings"]["existing"]).read_text()
        check("existing settings keep unrelated values byte-for-byte",
              json.loads(existing) == {"unrelated": [1, 2], "theme": "dark"}, existing)
        target = Path(fixtures["settings"]["target"]).read_text()
        linked_path = Path(fixtures["settings"]["symlink"])
        check("a symlinked settings file stays a symlink with its target intact",
              linked_path.is_symlink() and json.loads(target) == {"keepMe": 7}, target)
        if os.geteuid() != 0:
            Path(fixtures["settings"]["unreadable"]).chmod(0o600)

    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


def installed_pi_package():
    import shutil as _sh
    pi = _sh.which("pi")
    if not pi:
        return None
    cur = Path(pi).resolve()
    for d in [cur, *cur.parents]:
        if (d / "package.json").is_file():
            try:
                if json.loads((d / "package.json").read_text()).get("name") == \
                        "@earendil-works/pi-coding-agent":
                    return d
            except (OSError, ValueError):
                pass
    return None


NODE_HARNESS = r"""
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { execFileSync } from "node:child_process";

const fixtures = JSON.parse(fs.readFileSync(process.env.FIXTURES, "utf8"));
const packageRoot = process.env.PACKAGE_ROOT;
const results = [];
const record = (name, ok, detail = "") =>
  results.push({ name, ok: Boolean(ok), detail: String(detail) });
const view = await import("./src/view.ts");
let factory = null;
if (process.env.HAS_TYPEBOX === "1") {
  factory = (await import("./src/index.ts")).default;
} else {
  results.push({ name: "factory command/UI lifecycle checks", skip: true,
                 detail: "installed Pi typebox unavailable" });
}
const ANSI = /\x1b\[[0-9;?]*[ -/]*[@-~]/g;
const strip = (s) => String(s).replace(ANSI, "");

function fakeTui() {
  return { requested: 0, requestRender() { this.requested++; }, terminal: { columns: 80, rows: 24 } };
}
function fakeTheme() {
  return {
    fg: (_c, s) => `\x1b[36m${s}\x1b[0m`,
    bg: (_c, s) => s,
    bold: (s) => `\x1b[1m${s}\x1b[0m`,
    dim: (s) => `\x1b[2m${s}\x1b[0m`,
    accent: (s) => s,
  };
}
function fakeUi(mode) {
  const ui = {
    mode, widgets: new Map([["other-ext", "other-widget"]]),
    footer: "existing-footer", calls: [], footerCalls: 0, customCalls: [],
    setWidget(key, content, options) {
      this.calls.push({ key, content, options });
      if (content === undefined) this.widgets.delete(key);
      else if (Array.isArray(content)) this.widgets.set(key, content);
      else this.widgets.set(key, content(this.tui || fakeTui(), fakeTheme()));
    },
    setFooter() { this.footerCalls++; },
    notify(message, type) { this.lastNotify = { message, type }; },
    custom(componentFactory, options) {
      return new Promise((resolve) => {
        this.customCalls.push({ componentFactory, options, resolve });
      });
    },
    get theme() { return fakeTheme(); },
  };
  return ui;
}

// 1. Snapshots and row rendering from the core renderer JSON.
for (const tick of [0, 1, 2]) {
  const repo = fixtures[`snap${tick}`];
  const doc = await view.readProgressDoc(repo, packageRoot, 5000);
  const plain = view.progressLines(doc);
  const jsonRow = doc?.groups?.[0];
  const spans = view.progressRows(doc);
  record(`row snapshot tracks ${tick}/2 from core JSON`,
         doc?.groups?.length === 1 && plain.length === 1
         && plain.join("\n").includes(`⚙ snap${tick}`)
         && strip(plain.join("\n")).includes(`${tick}/2`)
         && spans.length === 1 && spans[0].length > 1
         && spans[0].some((s) => /^#[0-9a-f]{6}$/i.test(s.color || "")),
         JSON.stringify({ plain, spans, row: jsonRow }).slice(0, 700));
}
{
  const doc = await view.readProgressDoc(fixtures.partial, packageRoot, 5000);
  const text = strip(view.progressLines(doc).join("\n"));
  record("a partial task counts toward total but not done", text.includes("0/2"), text);
  const blocked = await view.readProgressDoc(fixtures.blocked, packageRoot, 5000);
  const blockedText = strip(view.progressLines(blocked).join("\n"));
  record("blocked row shows blocked phase and 0/2",
         blockedText.includes("blocked") && blockedText.includes("0/2")
         && view.detailLines(blocked).join("\n").includes("blocked"),
         blockedText);
  const finishedDoc = await view.readProgressDoc(fixtures.finished, packageRoot, 5000);
  record("a finished run renders no bar", view.progressLines(finishedDoc).length === 0
         && view.progressRows(finishedDoc).length === 0, JSON.stringify(finishedDoc));
  const none = await view.readProgressDoc(fixtures.no_run, packageRoot, 5000);
  record("no run renders no bar and no detail",
         view.progressLines(none).length === 0 && view.fullTextView(none) === "",
         JSON.stringify(none));
}

// 2. Master + sub-plan rows, pinned/other-worktree selection and detail.
{
  const doc = await view.readProgressDoc(fixtures.master, packageRoot, 5000);
  const lines = strip(view.progressLines(doc).join("\n")).split("\n").filter(Boolean);
  const roles = (doc?.groups || []).map((g) => g.role);
  record("master and sub-plan rows both render in order",
         lines.length >= 2 && lines.some((l) => l.includes("alpha-master"))
         && lines.some((l) => l.includes("alpha-sub-01-foundation"))
         && roles.includes("pinned") && roles.some((r) => r === "master" || r === "child"),
         JSON.stringify({ lines, roles }));
  const detail = view.detailLines(doc).join("\n");
  record("plan detail lists stages, tasks and gate counts",
         detail.includes("Stage 1") && detail.includes("task1")
         && /gate\s*1\/1/i.test(detail) && detail.includes("Task 1.1"),
         detail);
  const masterDoc = await view.readProgressDoc(fixtures.master, packageRoot, 5000);
  const masterId = masterDoc.groups.find((g) => g.role === "master")?.id;
  const masterDetail = view.detailLines(masterDoc, masterId).join("\n");
  record("master detail lists its sub-plan register",
         masterDetail.includes("Sub-plan 1") || masterDetail.includes("sub-plan"),
         masterDetail);
  const alpha = await view.readProgressDoc(fixtures.mainwt, packageRoot, 5000);
  const beta = await view.readProgressDoc(fixtures.betawt, packageRoot, 5000);
  const alphaText = strip(view.progressLines(alpha).join("\n"));
  const betaText = strip(view.progressLines(beta).join("\n"));
  record("pinned selection follows the payload worktree",
         alphaText.includes("alpha") && !alphaText.includes("beta")
         && betaText.includes("beta") && !betaText.includes("alpha"),
         JSON.stringify({ alphaText, betaText }));
}

// 3. Palette colors, ANSI rows, plain text fallback, width truncation.
{
  const doc = await view.readProgressDoc(fixtures.snap1, packageRoot, 5000);
  const ansi = view.ansiRows(doc, 200);
  const plain = view.progressLines(doc, 200);
  record("ANSI rows use truecolor spans and reset each line",
         ansi.length === 1 && ansi[0].includes("\x1b[38;2;") && ansi[0].includes("\x1b[0m")
         && plain.length === 1 && !/\x1b/.test(plain[0]));
  const palette = doc.palette;
  record("palette carries the renderer's five role colors",
         palette && Object.values(palette).every((c) => /^#[0-9a-f]{6}$/i.test(c)),
         JSON.stringify(palette));
  const wideDoc = await view.readProgressDoc(fixtures.wide, packageRoot, 5000);
  const narrow = view.ansiRows(wideDoc, 20);
  const narrowPlain = view.progressLines(wideDoc, 20);
  record("narrow width truncates every row with an ellipsis and fits width",
         narrow.length === 1 && view.textWidth(strip(narrow[0])) <= 20
         && narrowPlain[0].endsWith("…") && strip(narrow[0]).endsWith("…"),
         JSON.stringify({ narrow, narrowPlain }));
  record("ascii and wide characters use terminal cell widths",
         view.textWidth("ab") === 2 && view.textWidth("计划") === 4
         && view.textWidth("😀") === 2 && view.textWidth("e\u0301") === 1,
         JSON.stringify({ a: view.textWidth("ab"), cjk: view.textWidth("计划"),
                          emoji: view.textWidth("😀"), combining: view.textWidth("e\u0301") }));
  const longDoc = {
    groups: [{ id: "long", role: "pinned", name: "long-plan", plan: "/tmp/long.md",
      done: 0, total: 15, stage: 1, stage_count: 1, phase: "task", task: "1.1",
      line_spans: [{ text: "⚙ long-plan", color: "#008c2f" }] }],
    details: { long: { stages: [{ number: 1, name: "Work", gate_checked: 0,
      gate_total: 1, tasks: Array.from({ length: 15 }, (_, i) => ({
        id: `1.${i + 1}`, title: `task ${i + 1}`, status: "open" })) }], subplans: [] } },
  };
  let closed = false;
  const scrollOverlay = new view.PlanViewOverlay({
    doc: longDoc, theme: fakeTheme(), keybindings: { matches: () => false },
    tui: fakeTui(), done: () => { closed = true; },
  });
  const scrollFirst = strip(scrollOverlay.render(80).join("\n"));
  scrollOverlay.handleInput("\x1b[6~");
  const scrollSecond = strip(scrollOverlay.render(80).join("\n"));
  record("plan-view overlay scrolls long detail with PgDn instead of truncating",
         !/task 15/.test(scrollFirst) && /PgUp\/PgDn scroll/.test(scrollFirst)
         && /task 15/.test(scrollSecond) && /PgUp\/PgDn scroll/.test(scrollSecond)
         && !closed, JSON.stringify({ scrollFirst: scrollFirst.slice(-120),
                                       scrollSecond: scrollSecond.slice(-180) }));
}

// 3b. An open view follows the run, and its two modes: beside the editor, or centred.
{
  const planDoc = (ticked, extra = []) => ({
    groups: [
      { id: "aa", role: "pinned", name: "first", done: 0, total: 1, phase: "task", task: "1.1",
        line_spans: [{ text: "⚙ first" }] },
      { id: "bb", role: "other", name: "second", done: ticked, total: 30, line_spans: [{ text: "second" }] },
      ...extra,
    ],
    details: {
      aa: { stages: [{ number: 1, name: "One", gate_checked: 0, gate_total: 1,
        tasks: [{ id: "1.1", title: "alpha", status: "open" }] }], subplans: [] },
      bb: { stages: [{ number: 1, name: "Two", gate_checked: 0, gate_total: 1,
        tasks: Array.from({ length: 30 }, (_, i) => ({ id: `1.${i + 1}`, title: `beta ${i + 1}`,
          status: i < ticked ? "done" : "open" })) }], subplans: [] },
    },
  });
  const open = (side, rows = 45) => {
    const seen = { done: 0, unfocus: [] };
    const tui = fakeTui();
    tui.terminal = { columns: 140, rows };
    const pane = new view.PlanViewOverlay({ doc: planDoc(0), tui, theme: fakeTheme(), side,
      keybindings: { matches: () => false }, done: () => { seen.done++; } });
    pane.handle = { unfocus: (...args) => { seen.unfocus.push(args); }, isFocused: () => true };
    const text = () => strip(pane.render(60).join("\n"));
    return { pane, seen, tui, text };
  };
  const a = open(true);
  a.pane.handleInput("\x1b[B");
  const before = a.text();
  const asked = a.tui.requested;
  a.pane.setDoc(planDoc(1));
  const after = a.text();
  record("setDoc shows a ticked task and asks for a redraw",
         /\[open\] Task 1\.1: beta 1\b/.test(before) && /\[done\] Task 1\.1: beta 1\b/.test(after) && a.tui.requested > asked,
         JSON.stringify({ before, after, asked, now: a.tui.requested }));
  const long = planDoc(1);
  long.details.bb.stages[0].tasks[0].title = "a title longer than the pane ".repeat(8);
  a.pane.setDoc(long);
  long.details.bb.stages[0].name = "a name longer than the pane ".repeat(8);
  a.pane.setDoc(structuredClone(long));
  record("a name or title longer than the pane leaves the gate count and the mark in view",
         /Stage 1 \(gate \d+\/\d+\): a name longer/.test(a.text())
         && /\[done\] Task 1\.1: a title longer/.test(a.text()), a.text());
  record("setDoc keeps the selected plan by its id",
         /▶ second/.test(before) && /▶ second/.test(after)
         && (a.pane.setDoc({ ...planDoc(1), groups: [{ id: "new", name: "newer", role: "other",
              line_spans: [{ text: "newer" }] }, ...planDoc(1).groups] }), /▶ second/.test(a.text())), a.text());
  a.pane.handleInput("G");
  const bottom = a.text();
  const short = planDoc(1);
  short.details.bb.stages[0].tasks.length = 1;
  a.pane.setDoc(short);
  const shortened = a.text();
  record("setDoc keeps the scroll in range",
         /beta 30/.test(bottom) && a.pane.scroll === 0 && /\[done\] Task 1\.1: beta 1\b/.test(shortened),
         JSON.stringify({ scroll: a.pane.scroll, shortened }));
  a.pane.setDoc({ ...planDoc(1), groups: planDoc(1).groups.slice(0, 1) });
  record("a selected plan that is gone gives way to the one being executed", /▶ ⚙ first/.test(a.text()), a.text());
  a.pane.setDoc({ groups: [] });
  record("an open view with nothing left in flight says so", /no plan in flight/i.test(a.text()), a.text());

  const wide = view.paneOptions?.(140);
  const least = view.paneOptions?.(100);
  const narrow = view.paneOptions?.(90);
  record("paneOptions: beside the editor from 100 columns, centred below",
         wide?.anchor === "top-right" && wide.nonCapturing === true && wide.width === "45%" && wide.margin === 1
         && least?.nonCapturing === true
         && narrow?.anchor === "center" && !narrow.nonCapturing && narrow.width === "80%" && narrow.maxHeight === 24,
         JSON.stringify({ wide, least, narrow }));

  const b = open(true);
  b.pane.handleInput("\x1b");
  record("beside the editor, Esc gives the keyboard back and leaves the view open",
         b.seen.unfocus.length === 1 && b.seen.unfocus[0].length === 0 && b.seen.done === 0, JSON.stringify(b.seen));
  b.pane.handleInput("\r");
  record("beside the editor, Enter does the same", b.seen.unfocus.length === 2 && b.seen.done === 0, JSON.stringify(b.seen));
  b.pane.handleInput("q");
  record("beside the editor, q closes the view", b.seen.done === 1, JSON.stringify(b.seen));
  const c = open(false);
  c.pane.handleInput("\x1b");
  c.pane.handleInput("\r");
  record("centred, Esc and Enter close the view as before",
         c.seen.done === 2 && c.seen.unfocus.length === 0, JSON.stringify(c.seen));
  const tall = (o) => { o.pane.handleInput("\x1b[B"); return o.pane.render(60).length; };
  const at = [24, 30, 45].map((rows) => [rows, tall(open(true, rows))]);
  record("beside the editor, the view takes at most half the screen's rows",
         at.every(([rows, lines]) => lines > 5 && lines <= rows / 2), JSON.stringify(at));
  const d = open(true);
  const first = tall(d);
  d.tui.terminal.rows = 24;
  record("a terminal made shorter at the same width gets a shorter view",
         first > 12 && d.pane.render(60).length <= 12, JSON.stringify({ first, then: d.pane.render(60).length }));
  const e = open(true);
  const moved = planDoc(0);
  moved.groups[0].role = "other";
  moved.groups[1].role = "pinned";
  e.pane.setDoc(moved);
  record("with no plan picked, the view goes on to the plan the run moved to", /▶ second/.test(e.text()), e.text());
  record("the keys fit the narrowest pane beside the editor",
         /q close$/.test(strip(e.pane.render(45).at(-1))), strip(e.pane.render(45).at(-1)));
}

// 4. Widget runtime: TUI, RPC/print, poll, lifecycle, existing UI retention.
{
  const ui = fakeUi("tui");
  const ctx = { mode: "tui", hasUI: true, cwd: fixtures.snap0, ui };
  let docs = [await view.readProgressDoc(fixtures.snap0, packageRoot, 5000)];
  let reads = 0;
  const runtime = view.createViewRuntime({
    packageRoot, pollMs: 25, timeoutMs: 2000,
    readDoc: async () => { reads++; return docs[reads - 1] ?? docs[docs.length - 1]; },
  });
  await runtime.start(ctx);
  await runtime.refreshNow();
  const widgetCall = ui.calls.find((c) => c.key === view.VIEW_WIDGET_KEY);
  const comp = ui.widgets.get(view.VIEW_WIDGET_KEY);
  const firstRender = comp?.render ? comp.render(80) : [];
  record("TUI widget mounts above the editor through setWidget",
         widgetCall && typeof widgetCall.content === "function"
         && (widgetCall.options?.placement === undefined
             || widgetCall.options?.placement === "aboveEditor"),
         JSON.stringify(ui.calls.map((c) => ({ k: c.key, o: c.options }))));
  record("widget renders the row with ANSI colors for the TUI",
         firstRender.length === 1 && strip(firstRender.join("\n")).includes("0/2")
         && firstRender.join("\n").includes("\x1b[38;2;"), firstRender.join("\n"));
  record("widget retains existing footer and other widgets",
         ui.footerCalls === 0 && ui.footer === "existing-footer"
         && ui.widgets.get("other-ext") === "other-widget");
  docs.push(await view.readProgressDoc(fixtures.snap1, packageRoot, 5000));
  await runtime.refreshNow();
  const secondRender = ui.widgets.get(view.VIEW_WIDGET_KEY).render(80);
  record("a state change redraws the same widget without a duplicate bar",
         strip(secondRender.join("\n")).includes("1/2")
         && ui.calls.filter((c) => c.key === view.VIEW_WIDGET_KEY).length === 1,
         JSON.stringify({ secondRender, calls: ui.calls.length }));
  const resized = ui.widgets.get(view.VIEW_WIDGET_KEY).render(18);
  record("widget render width truncates rows to the supplied width",
         resized.every((line) => view.textWidth(strip(line)) <= 18)
         && resized[0].includes("…"), resized.join("\n"));
  docs.push(await view.readProgressDoc(fixtures.no_run, packageRoot, 5000));
  await runtime.refreshNow();
  record("a no-run refresh clears only this widget and keeps other widgets",
         !ui.widgets.has(view.VIEW_WIDGET_KEY) && ui.widgets.get("other-ext") === "other-widget");
  // external edit poll
  const before = reads;
  docs = [await view.readProgressDoc(fixtures.snap2, packageRoot, 5000)];
  await new Promise((r) => setTimeout(r, 80));
  const polled = ui.widgets.get(view.VIEW_WIDGET_KEY);
  record("a bounded poll detects external state changes",
         reads > before && polled && strip(polled.render(80).join("\n")).includes("2/2"),
         JSON.stringify({ before, reads }));
  // start twice does not duplicate timers
  const readsBeforeStart = reads;
  await runtime.start(ctx);
  await new Promise((r) => setTimeout(r, 80));
  record("starting an active widget does not create a second poll timer",
         reads - readsBeforeStart <= 7, JSON.stringify({ reads, readsBeforeStart }));
  runtime.stop();
  const stoppedReads = reads;
  await new Promise((r) => setTimeout(r, 70));
  record("stop releases the timer and clears only its own widget",
         reads === stoppedReads && !ui.widgets.has(view.VIEW_WIDGET_KEY)
         && ui.widgets.get("other-ext") === "other-widget");
}
{
  const ui = fakeUi("rpc");
  const ctx = { mode: "rpc", hasUI: true, cwd: fixtures.snap2, ui };
  const runtime = view.createViewRuntime({ packageRoot, pollMs: 1000, timeoutMs: 3000 });
  await runtime.start(ctx);
  await runtime.refreshNow();
  const widgetCall = ui.calls.find((c) => c.key === view.VIEW_WIDGET_KEY);
  record("RPC widget uses plain string lines with no terminal escapes",
         Array.isArray(widgetCall?.content)
         && widgetCall.content.join("\n").includes("2/2")
         && !/\x1b/.test(widgetCall.content.join("\n")),
         JSON.stringify(widgetCall));
  runtime.stop();
}
{
  const ui = fakeUi("print");
  const ctx = { mode: "print", hasUI: false, cwd: fixtures.snap0, ui };
  const runtime = view.createViewRuntime({ packageRoot, pollMs: 1000, timeoutMs: 3000 });
  await runtime.start(ctx);
  record("absent UI mounts no widget and starts no bar renderer",
         ui.calls.length === 0);
  runtime.stop();
}

// The [ Plan ] button: drawn in fullscreen mode only, where Pi hands a widget its clicks.
{
  const runtime = view.createViewRuntime({ packageRoot, pollMs: 1000, timeoutMs: 3000 });
  const ui = fakeUi("tui");
  ui.tui = { ...fakeTui(), mode: "fullscreen" };
  const ctx = { mode: "tui", hasUI: true, cwd: fixtures.master, ui };
  const toggled = [];
  runtime.setToggle?.((c) => toggled.push(c));
  await runtime.start(ctx);
  const bar = ui.widgets.get(view.VIEW_WIDGET_KEY);
  const at = (w) => bar.render(w).map(strip);
  const free = view.progressLines(await view.readProgressDoc(fixtures.master, packageRoot, 5000));
  const wide = at(200);
  record("the first bar row, and no other, ends in [ Plan ]",
         wide.length > 1 && wide[0] === free[0] + " [ Plan ]" && wide.slice(1).join() === free.slice(1).join(),
         wide.join("\n"));
  const cut = at(40);
  record("a row longer than the bar is cut and keeps its button",
         cut[0].endsWith("… [ Plan ]") && view.textWidth(cut[0]) === 40 && view.textWidth(cut[1]) === 40,
         cut.join("\n"));
  record("the button is drawn from 24 columns", at(24)[0].endsWith("[ Plan ]") && !at(23)[0].includes("[ Plan"),
         at(24)[0] + " / " + at(23)[0]);
  bar.render(200);
  const start = view.textWidth(free[0]) + 1;
  const mouse = (type, x, y = 0, button = "left") =>
    bar.handleMouse?.({ type, button, x, y, screenX: x, screenY: y, width: 200, height: wide.length });
  const press = mouse("press", start);
  record("a press on the button is taken without the keyboard", press?.handled === true && !press.focus && !press.capture
         && toggled.length === 0, JSON.stringify(press));
  mouse("click", start);
  mouse("click", start + 7);
  record("a click on either end of the button runs the command on the session's context",
         toggled.length === 2 && toggled[0] === ctx, String(toggled.length));
  const outside = [["press", start - 1], ["click", start - 1], ["click", start + 8], ["press", 3], ["click", start, 1],
    ["press", start, 0, "right"], ["click", start, 0, "middle"], ["drag", start], ["move", start], ["wheel", start]]
    .map((e) => mouse(...e));
  record("nothing else on the bar is taken, so its text can be selected",
         outside.every((r) => r === undefined) && toggled.length === 2, JSON.stringify(outside));
  ui.tui.mode = "regular";
  record("in regular mode, where no click arrives, there is no button",
         at(200).join() === free.join() && mouse("click", start) === undefined && toggled.length === 2, at(200).join("\n"));
  runtime.stop();
}

// 5. Commands through the extension factory: plan-view overlay, text mode, utility routes.
if (factory) await (async () => {
function makePi(initialCommands = [], settingsImpl = () => null) {
  const handlers = new Map();
  const commands = {};
  const tools = {};
  const pi = {
    handlers, commands, tools, sent: [], warnings: [],
    on(event, fn) { (handlers.get(event) || handlers.set(event, []).get(event)).push(fn); return () => {}; },
    registerCommand(name, opts) { commands[name] = opts; },
    registerTool(def) { tools[def.name] = def; },
    getAllTools() { return Object.keys(tools).map((name) => ({ name })); },
    getCommands() { return initialCommands; },
    getSettings() { return settingsImpl(); },
    sendUserMessage(text, options) { this.sent.push({ text, options }); },
  };
  return pi;
}
function sessionCtx(ui, cwd, sid = "sess-view") {
  return {
    mode: ui?.mode || "print", hasUI: Boolean(ui), cwd, ui,
    sessionManager: { getSessionId: () => sid },
    model: { provider: "p", id: "m", contextWindow: 1000 },
  };
}
async function emitSession(pi, event, ctx) {
  for (const fn of pi.handlers.get(event) || []) await fn({ reason: "new" }, ctx);
}

{
  const ui = fakeUi("tui");
  const pi = makePi();
  factory(pi);
  const ctx = sessionCtx(ui, fixtures.master);
  await emitSession(pi, "session_start", ctx);
  record("extension installs plan-view and utility commands on session start",
         ["plan-view", "backlog", "decisions", "project-maturity",
          "planning-diagnose"].every((n) => typeof pi.commands[n]?.handler === "function"),
         JSON.stringify(Object.keys(pi.commands)));
  // plan-view overlay: keyboard navigable, resize safe and selection changes detail.
  const pending = pi.commands["plan-view"].handler("", ctx);
  for (let i = 0; i < 150 && ui.customCalls.length === 0; i++) {
    await new Promise((r) => setTimeout(r, 20));
  }
  const call = ui.customCalls[0];
  record("plan-view opens an overlay custom component",
         call && call.options?.overlay === true, JSON.stringify(call?.options));
  const tui = fakeTui();
  let doneValue;
  let component;
  const keybindings = {
    matches(data, action) {
      return ({ "\x1b[A": "tui.select.up", "\x1b[B": "tui.select.down",
                "\r": "tui.select.confirm", "\x1b": "tui.select.cancel" })[data] === action;
    },
  };
  const done = (value) => {
    doneValue = value;
    if (call) call.resolve(value);
  };
  component = call.componentFactory(tui, fakeTheme(), keybindings, done);
  const overlayWide = component.render(90);
  const overlayText = strip(overlayWide.join("\n"));
  record("plan-view overlay shows group rows and selected stage/task detail",
         overlayWide.length > 2 && /Stage 1/.test(overlayText)
         && /Task 1\.1/.test(overlayText) && overlayText.includes("alpha-sub-01-foundation"),
         overlayText.slice(0, 500));
  const overlayNarrow = component.render(24);
  record("plan-view overlay truncates every line to the terminal width",
         overlayNarrow.every((line) => view.textWidth(strip(line)) <= 24),
         overlayNarrow.map((l) => view.textWidth(strip(l))).join(","));
  const beforeSelect = overlayText;
  component.handleInput("\x1b[B");
  const moved = strip(component.render(90).join("\n"));
  record("plan-view overlay moves selection with the keyboard",
         moved !== beforeSelect && /alpha-master-plan|sub-plan/i.test(moved),
         moved.slice(0, 300));
  component.handleInput("\x1b");
  await pending;
  record("plan-view overlay closes with escape and resolves",
         doneValue === undefined || doneValue === null, String(doneValue));
  // Beside the editor: the handler returns at once, the view follows the run, and the
  // command, a shutdown and focus act on the open view.
  const settle = () => new Promise((r) => setTimeout(r, 20));
  const openSide = async (args) => {
    const at = ui.customCalls.length;
    await pi.commands["plan-view"].handler(args, ctx);
    const side = ui.customCalls[at];
    const seen = { focus: 0, unfocus: 0, closed: false };
    const wideTui = fakeTui();
    wideTui.terminal.columns = 140;
    const shown = side?.componentFactory(wideTui, fakeTheme(), keybindings,
      (value) => { seen.closed = true; side.resolve(value); });
    side?.options.onHandle({ focus: () => { seen.focus++; }, unfocus: () => { seen.unfocus++; },
      isFocused: () => false });
    return { side, seen, shown };
  };
  const first = await openSide("");
  record("plan-view beside the editor returns at once and does not take the keyboard",
         first.side && first.side.options.overlayOptions().nonCapturing === true && first.seen.focus === 0
         && !first.seen.closed, JSON.stringify(first.seen));
  const planFile = fixtures.master + "/docs/plans/2026-08-02-alpha-sub-01-foundation-plan.md";
  const planText = fs.readFileSync(planFile, "utf8");
  fs.writeFileSync(planFile, planText.replace("task2", "renamed thing"));
  for (const fn of pi.handlers.get("tool_result") || []) await fn({ toolName: "edit" }, ctx);
  let followed = "";
  for (let i = 0; i < 150 && !followed.includes("renamed thing"); i++) {
    await settle();
    followed = strip(first.shown.render(90).join("\n"));
  }
  fs.writeFileSync(planFile, planText);
  record("an open view gets a change that leaves the bar's rows alone",
         followed.includes("renamed thing"), followed);
  await pi.commands["plan-view"].handler("focus", ctx);
  record("plan-view focus gives the open view the keyboard", first.seen.focus === 1 && !first.seen.closed,
         JSON.stringify(first.seen));
  const calls = ui.customCalls.length;
  await pi.commands["plan-view"].handler("", ctx);
  await settle();
  record("plan-view again closes the open view", first.seen.closed && ui.customCalls.length === calls,
         JSON.stringify(first.seen));
  const second = await openSide("focus");
  record("plan-view focus with no view open opens it with the keyboard", second.seen.focus === 1,
         JSON.stringify(second.seen));
  second.shown.dispose();
  const third = await openSide("");
  record("a view the host took away does not block the next one", Boolean(third.side), String(ui.customCalls.length));
  // The bar's button opens and closes through the command's own code.
  third.seen.closed || third.shown.done(undefined);
  await settle();
  ui.widgets.get(view.VIEW_WIDGET_KEY).tui.mode = "fullscreen";
  const clickButton = async () => {
    const bar = ui.widgets.get(view.VIEW_WIDGET_KEY);
    const x = strip(bar.render(200)[0]).indexOf("[ Plan ]");
    bar.handleMouse?.({ type: "click", button: "left", x, y: 0, width: 200, height: 1 });
    await settle();
  };
  const countBefore = ui.customCalls.length;
  await clickButton();
  for (let i = 0; i < 150 && ui.customCalls.length === countBefore; i++) await settle();
  const byButton = ui.customCalls[countBefore];
  let buttonClosed = 0;
  const opened = () => byButton?.componentFactory({ ...fakeTui(), terminal: { columns: 140, rows: 45 } }, fakeTheme(),
    keybindings, (value) => { buttonClosed++; byButton.resolve(value); });
  opened();
  await clickButton();
  record("a click opens the view and a second one closes it",
         byButton && buttonClosed === 1 && ui.customCalls.length === countBefore + 1,
         JSON.stringify({ calls: ui.customCalls.length - countBefore, buttonClosed }));
  const fourth = await openSide("");
  await clickButton();
  record("a click closes a view the command opened", fourth.seen.closed, JSON.stringify(fourth.seen));
  // A session replaced while the plan is being read: Pi's stale context throws on every read.
  const unhandled = [];
  const onUnhandled = (e) => unhandled.push(String(e));
  process.on("unhandledRejection", onUnhandled);
  Object.defineProperty(ctx, "cwd", { configurable: true, get() { throw new Error("stale context"); } });
  await clickButton();
  Object.defineProperty(ctx, "cwd", { configurable: true, writable: true, value: fixtures.master });
  Object.defineProperty(ctx, "ui", { configurable: true, get() { throw new Error("stale context"); } });
  await clickButton();
  Object.defineProperty(ctx, "ui", { configurable: true, writable: true, value: ui });
  await settle();
  process.off("unhandledRejection", onUnhandled);
  record("a click on a session that is gone is dropped, never an unhandled error", unhandled.length === 0,
         unhandled.join("; "));
  const last = await openSide("");
  record("and the command still opens the view after it", Boolean(last.side), String(ui.customCalls.length));
  // Utility routes hand off to the bundled skills with the argument line.
  for (const [name, skill] of [["backlog", "backlog"], ["decisions", "decisions"],
                                ["project-maturity", "project-maturity"]]) {
    pi.commands[name].handler("list arg", ctx);
  }
  const SKILL_ROUTE = "skill" + ":";
  record("utility commands route to their bundled skills with arguments",
         pi.sent.some((s) => s.text === "/" + SKILL_ROUTE + "backlog list arg"
                       && s.options?.expandPromptTemplates === true)
         && pi.sent.some((s) => s.text === "/" + SKILL_ROUTE + "decisions list arg")
         && pi.sent.some((s) => s.text === "/" + SKILL_ROUTE + "project-maturity list arg"),
         JSON.stringify(pi.sent));
  // Diagnostics lists registered commands.
  ui.lastNotify = null;
  await pi.commands["planning-diagnose"].handler("", ctx);
  record("diagnose reports the installed view commands",
         ui.lastNotify && ui.lastNotify.message.includes("commands:")
         && ui.lastNotify.message.includes("plan-view"),
         ui.lastNotify?.message);
  // Shutdown clears the widget/timers.
  await emitSession(pi, "session_shutdown", ctx);
  record("session shutdown closes the open view", last.seen.closed, JSON.stringify(last.seen));
  record("session shutdown releases the widget and its timer",
         !ui.widgets.has(view.VIEW_WIDGET_KEY)
         && ui.widgets.get("other-ext") === "other-widget");
}
{
  // Headless/RPC text equivalent and print behavior, no terminal escapes.
  const ui = fakeUi("rpc");
  const pi = makePi();
  factory(pi);
  const ctx = sessionCtx(ui, fixtures.snap1);
  await emitSession(pi, "session_start", ctx);
  await pi.commands["plan-view"].handler("", ctx);
  record("plan-view in RPC emits plain text with no terminal escapes",
         ui.lastNotify && ui.lastNotify.message.includes("1/2")
         && !/\x1b/.test(ui.lastNotify.message),
         ui.lastNotify?.message);
  await emitSession(pi, "session_shutdown", ctx);
}
{
  const pi = makePi();
  factory(pi);
  const written = [];
  const oldOut = process.stdout.write.bind(process.stdout);
  process.stdout.write = (chunk) => { written.push(String(chunk)); return true; };
  try {
    const ctx = sessionCtx(null, fixtures.snap1);
    await emitSession(pi, "session_start", ctx);
    await pi.commands["plan-view"].handler("", ctx);
  } finally {
    process.stdout.write = oldOut;
  }
  record("plan-view in print mode writes plain text without terminal escapes",
         written.join("").includes("1/2") && !/\x1b/.test(written.join("")),
         JSON.stringify(written));
}
{
  // User command conflicts are preserved visibly and fall back to unique names.
  const ui = fakeUi("tui");
  const SKILL_NAME = "skill" + ":";
  const initial = [
    { name: "plan-view", source: "prompt", sourceInfo: { path: "/user/commands/plan-view.md" } },
    { name: "backlog", source: "extension", sourceInfo: { path: "/other/ext.ts" } },
    { name: SKILL_NAME + "backlog", source: "skill", sourceInfo: { path: "/b/skills/backlog/SKILL.md" } },
  ];
  const pi = makePi(initial);
  factory(pi);
  const warnings = [];
  const oldErr = process.stderr.write.bind(process.stderr);
  process.stderr.write = (chunk) => { warnings.push(String(chunk)); return true; };
  try {
    pi.warnings = warnings;
    await emitSession(pi, "session_start", sessionCtx(ui, fixtures.snap1));
  } finally {
    process.stderr.write = oldErr;
  }
  const names = Object.keys(pi.commands);
  record("conflicting user commands are not shadowed; fallbacks are registered",
         !names.includes("plan-view") && !names.includes("backlog")
         && names.includes("planning-plan-view") && names.includes("planning-backlog")
         && names.includes("decisions") && names.includes("project-maturity")
         && pi.commands["decisions"] && pi.commands["project-maturity"],
         JSON.stringify(names));
  const diagCtx = sessionCtx(ui, fixtures.snap1);
  await pi.commands["planning-diagnose"].handler("", diagCtx);
  record("command conflicts are visible in diagnostics and stderr",
         (warnings.join("") + (ui.lastNotify?.message || "")).includes("plan-view")
         && (warnings.join("") + (ui.lastNotify?.message || "")).includes("backlog"),
         JSON.stringify({ warnings, diag: ui.lastNotify?.message }));
  await emitSession(pi, "session_shutdown", diagCtx);
}

// 6. Settings safety: missing, unreadable, malformed, symlinked and edited files
//    stay untouched and bad getSettings values fail safe.
{
  let allOk = true;
  const details = [];
  const snap = (f) => {
    try { return fs.existsSync(f) ? fs.readFileSync(f) : null; }
    catch { return "UNREADABLE"; }
  };
  for (const [name, file] of Object.entries(fixtures.settings)) {
    const before = snap(file);
    let symlinkBefore = false;
    try { symlinkBefore = fs.existsSync(file) && fs.lstatSync(file).isSymbolicLink(); } catch {}
    const pi = makePi([], () => {
      try { return JSON.parse(snap(file)); }
      catch { throw new Error(`bad settings: ${name}`); }
    });
    try {
      factory(pi);
      const ui = fakeUi("print");
      const ctx = sessionCtx(null, fixtures.snap0);
      ctx.getSettings = () => pi.getSettings();
      await emitSession(pi, "session_start", ctx);
      const turn = (pi.handlers.get("turn_end") || [])[0];
      if (typeof turn === "function") {
        const turnCtx = {
          cwd: fixtures.snap0,
          sessionManager: { getSessionId: () => "sess-settings", getBranch: () => [] },
          model: { provider: "p", id: "m", contextWindow: 1000 },
          getContextUsage: () => ({ tokens: 100, contextWindow: 1000, percent: 10 }),
        };
        await turn({}, turnCtx);
      }
      await emitSession(pi, "session_shutdown", ctx);
    } catch (e) {
      allOk = false;
      details.push(`${name}: threw ${e.message}`);
    }
    const after = snap(file);
    let symlinkAfter = false;
    try { symlinkAfter = fs.existsSync(file) && fs.lstatSync(file).isSymbolicLink(); } catch {}
    if (before instanceof Buffer || after instanceof Buffer) {
      if (!Buffer.isBuffer(before) || !Buffer.isBuffer(after) || !before.equals(after)) {
        allOk = false;
        details.push(`${name}: file changed`);
      }
    } else if (before !== after) {
      allOk = false;
      details.push(`${name}: file changed`);
    }
    if (symlinkBefore !== symlinkAfter) {
      allOk = false;
      details.push(`${name}: symlink state changed`);
    }
  }
  record("missing/unreadable/malformed/symlinked/edited settings fail safe and stay intact",
         allOk, details.join("; "));
}
{
  // Missing UI and absent ui methods never throw.
  let ok = true;
  try {
    const pi = makePi();
    factory(pi);
    const ctx = { mode: "json", hasUI: false, cwd: fixtures.snap0,
                  sessionManager: { getSessionId: () => "s" } };
    await emitSession(pi, "session_start", ctx);
    await emitSession(pi, "session_shutdown", ctx);
  } catch (e) {
    ok = false;
  }
  record("absent UI context completes session lifecycle without throwing", ok);
}
})();

// 7. Slow resolver: bounded renderer read, no crash/noise.
{
  const start = Date.now();
  let doc;
  let error = "";
  try {
    doc = await view.readProgressDoc(fixtures.snap0, packageRoot, 4500,
      { ...process.env, STAGED_PLANNING_CONFIG: fixtures.slow_config });
  } catch (e) {
    error = String(e);
    doc = null;
  }
  const elapsed = Date.now() - start;
  record("a slow resolver is bounded and renders safely",
         !error && elapsed < 5000 && (doc === null || Array.isArray(doc.groups)),
         JSON.stringify({ elapsed, error, doc }));
}

fs.writeFileSync(process.env.RESULT_FILE, JSON.stringify(results));
process.exit(0);
"""


if __name__ == "__main__":
    sys.exit(main())
