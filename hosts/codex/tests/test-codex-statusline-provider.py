#!/usr/bin/env python3
"""The built Codex plugin's status-line provider, driven over stdio as Codex drives it.

It runs plugins/codex/planning/scripts/statusline-provider.py, so it reads the renderer
the build ships beside it. A snapshot names the thread's folder in
thread.workspace.cwd and the client in app.cli_version, as codex-cli sends them.
SNAPSHOT is the rest of one codex-cli 0.177.3 sent, and the item line it expects is what
that Codex drew itself for the same state (the account's ids and times left out).
"""
import atexit
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# What this suite makes, and what the programs it starts leave in the temporary folder,
# goes in one folder that is removed at exit.
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp()
atexit.register(shutil.rmtree, tempfile.tempdir, ignore_errors=True)
# The provider keeps each project's plan view in the cache folder: a scratch one here.
CACHE = Path(tempfile.tempdir) / "cache"
os.environ["XDG_CACHE_HOME"] = str(CACHE)
sys.dont_write_bytecode = True

HERE = Path(__file__).resolve()
REPO = next(d for d in HERE.parents if (d / "core").is_dir() and (d / "hosts").is_dir())
PLUGIN = REPO / "plugins" / "codex" / "planning"
PROVIDER = PLUGIN / "scripts" / "statusline-provider.py"
PLAN_STATE = PLUGIN / "skills" / "executing-plans" / "scripts" / "plan-state.py"
RENDERER = PLUGIN / "skills" / "executing-plans" / "scripts" / "plan-progress.py"
URI = "ui://planning/plan-progress"
RAN, FAILURES = [], []
PLAN = """# Project Plan: Provider

## Stage 1: Bar

**Goal:** draw the bar.

### Task 1.1: First
- **Status:** [x]
- **Depends on:** none
- **Blocks:** Task 1.2
- **Dispatch:** NO
- **Test:** `true`

### Task 1.2: Second
- **Status:** [ ]
- **Depends on:** Task 1.1
- **Blocks:** none
- **Dispatch:** NO
- **Test:** `true`

### Stage 1 Gate
- [ ] `true`
"""
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@invalid", "-c", "core.hooksPath=/dev/null"]
ITEMS = ["model-with-reasoning", "current-dir", "git-branch", "branch-changes", "run-state",
         "permissions", "approval-mode", "context-used", "five-hour-limit", "weekly-limit",
         "task-progress"]
SNAPSHOT = {
    "account": {"rate_limits": [{"limit_id": "codex", "limit_name": "codex",
                                 "primary_limit": {"used_percent": 42.0, "window_minutes": 300},
                                 "secondary_limit": {"used_percent": 7.0, "window_minutes": 10080}}]},
    "config": {"statusline_items": ITEMS},
    "thread": {"agent": {"state": "ready"},
               "model": {"display_name": "GPT-6.3-Astra", "provider": "openai", "reasoning_level": "high"},
               "usage": {"context": {}},
               "approval": {"policy": "on-request", "reviewer": "user"},
               "permissions": {"display_name": "Workspace", "type": "managed"}},
}


def check(name, ok, why):
    RAN.append(name)
    if not ok:
        FAILURES.append(f"{name}: {why}")


def converse(messages, timeout=20, home=None):
    """Send JSON-RPC lines; return (replies by id, raw stdout lines)."""
    stdin = "".join(json.dumps(m) + "\n" for m in messages)
    env = dict({k: v for k, v in os.environ.items() if k != "XDG_CONFIG_HOME"}, HOME=str(home)) if home else None
    r = subprocess.run([sys.executable, "-u", str(PROVIDER)], input=stdin, capture_output=True,
                       text=True, timeout=timeout, cwd=PLUGIN, env=env)
    lines = [l for l in r.stdout.splitlines() if l.strip()]
    return {json.loads(l).get("id"): json.loads(l) for l in lines}, lines


def read(cwd, version="0.178.0", rid=2, snapshot=None):
    state = json.loads(json.dumps(snapshot or {}))
    state.setdefault("thread", {}).update({"workspace": {"cwd": str(cwd)}, "id": "t"})
    if version is not None:
        state["app"] = {"cli_version": version}
    return {"jsonrpc": "2.0", "id": rid, "method": "resources/read",
            "params": {"uri": URI, "_meta": {"com.openai/codex-statusline-state": state}}}


def tree(reply):
    return json.loads(reply["result"]["contents"][0]["text"])


def texts(node):
    if isinstance(node, str):
        return node
    if isinstance(node, dict):
        return "".join(texts(c) for c in node.get("children") or [])
    return ""


def call(name, args, rid=2):
    return {"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": {"name": name, "arguments": args}}


def views():
    """Every plan view in the scratch cache folder."""
    return sorted(CACHE.glob("staged-planning/plan-view/*/plan-view.md"))


def load_provider():
    sys.path.insert(0, str(PROVIDER.parent))
    spec = importlib.util.spec_from_file_location("statusline_provider", PROVIDER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    if not PROVIDER.is_file():
        print(f"FAIL: {PROVIDER} is missing; build the codex host first")
        return 1
    init = {"jsonrpc": "2.0", "id": 0, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
    with tempfile.TemporaryDirectory(prefix="codex-provider-") as tmp:
        tmp = Path(tmp)
        replies, lines = converse([init, {"jsonrpc": "2.0", "method": "notifications/initialized"},
                                   {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}])
        tools = replies.get(1, {}).get("result", {}).get("tools", [])
        eps = [e for t in tools for e in ((t.get("_meta") or {}).get("openai/ui") or {}).get("entrypoints", [])]
        check("tools/list holds one statusline entrypoint, Plan progress, and the plan_view tool",
              [t.get("name") for t in tools] == ["plan_progress", "plan_view"]
              and tools[0].get("title") == "Plan progress" and "_meta" not in tools[1]
              and tools[1].get("inputSchema", {}).get("required") == ["cwd"] and eps == [{"type": "statusline", "resourceUri": URI}]
              and len(lines) == 2,
              f"tools {tools!r}, {len(lines)} lines on stdout for 2 requests")

        repo = tmp / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "--template=", "-b", "run", str(repo)], check=True)
        (repo / "docs" / "plans").mkdir(parents=True)
        (repo / "docs" / "plans" / "2026-12-11-provider-plan.md").write_text(PLAN)
        subprocess.run(GIT + ["add", "-A"], cwd=repo, check=True)
        subprocess.run(GIT + ["commit", "-q", "-m", "plan"], cwd=repo, check=True)
        for rev, op, payload in ((0, "init", {"plan": "docs/plans/2026-12-11-provider-plan.md",
                                              "source": "test", "scope": "plan"}),
                                 (1, "transition", {"phase": "task", "stage": 1, "task": "1.2",
                                                    "task_desc": "Second"})):
            subprocess.run([sys.executable, str(PLAN_STATE), op, "--repo", str(repo),
                            "--expected-revision", str(rev), "--operation-id", op],
                           input=json.dumps(payload), capture_output=True, text=True, check=True)
        t0 = time.monotonic()
        replies, _ = converse([init, read(repo)])
        took = time.monotonic() - t0
        t = tree(replies[2]) if 2 in replies and "result" in replies[2] else None
        shown = texts(t)
        check("a project with a run gets its bar",
              isinstance(t, dict) and "1/2 (50%)" in shown and "T1.2" in shown and "█" in shown,
              f"tree {t!r}")
        check("a read answers inside Codex's 5-second deadline", took < 5, f"took {took:.1f} s")

        # The plan view file follows the run through the same reads.
        first = views()
        body = first[0].read_text() if first else ""
        check("a read for a project with a run leaves its plan view, holding the run's tasks",
              len(first) == 1 and "- ✔ 1.1 First" in body and "- **▶ ○ 1.2 Second**" in body, f"{first}: {body}")
        plan_file = repo / "docs" / "plans" / "2026-12-11-provider-plan.md"
        # One server, two reads, the tick between them, as a session sees it.
        server = subprocess.Popen([sys.executable, "-u", str(PROVIDER)], stdin=subprocess.PIPE, cwd=PLUGIN,
                                  stdout=subprocess.PIPE, text=True)
        try:
            for rid, body in ((2, PLAN), (3, PLAN.replace("[ ]", "[x]", 1))):
                plan_file.write_text(body)
                server.stdin.write(json.dumps(read(repo, rid=rid)) + "\n")
                server.stdin.flush()
                server.stdout.readline()
        finally:
            server.stdin.close()
            server.wait(timeout=10)
            server.stdout.close()
        body = first[0].read_text() if first else ""
        check("a later read of the same server shows a tick", "✔ 1.2 Second" in body, body)
        plan_file.write_text(PLAN)

        # A row is the renderer's own text line: same characters, same colours.
        # HOME is the scratch folder, as in converse(home=tmp): the owner's own records
        # resolver, if one is configured there, must not move this repo's plans.
        def renderer(cwd, *args):
            env = {k: v for k, v in os.environ.items() if k != "XDG_CONFIG_HOME"}
            r = subprocess.run([sys.executable, str(RENDERER), *args], cwd=cwd, text=True,
                               input=json.dumps({"cwd": str(cwd)}), capture_output=True, check=True,
                               env=dict(env, HOME=str(tmp)))
            return r.stdout
        want = re.sub(r"\x1b\[[0-9;]*m", "", renderer(repo)).splitlines()
        rows = (t or {}).get("children") or []
        check("the row reads as the status line reads, character for character",
              [texts(r) for r in rows] == want and len(want) == 1 and want[0].startswith("\u2699 "),
              f"rows {[texts(r) for r in rows]!r}, status line {want!r}")
        palette = json.loads(renderer(repo, "--json"))["palette"]
        kids = rows[0].get("children") if rows else []
        coloured = {c["children"][0]: c["props"]["color"] for c in kids if isinstance(c, dict)}
        fill = [v for k, v in coloured.items() if set(k) == {"\u2588"}]
        name = [v for k, v in coloured.items() if k.startswith("\u2699 ")]
        empty_cells = [v for k, v in coloured.items() if k.startswith("\u2591")]
        check("the fill is the renderer's green, the running plan's name its cyan, the rest of the bar metadata",
              fill == [palette["green"]] and name == [palette["cyan"]]
              and empty_cells == ["status-metadata"],
              f"pieces {coloured!r}")
        check("a row keeps its spaces: one text element with preserveWhitespace and no clamp",
              bool(rows) and all(r.get("type") == "text" and r.get("props") == {"preserveWhitespace": True}
                                 for r in rows),
              f"rows {rows!r}")

        # A master and its sub-plans: tree glyphs, and every bar on one column.
        tree_repo = tmp / "tree"
        (tree_repo / "docs" / "plans").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "--template=", "-b", "run", str(tree_repo)], check=True)
        master = "2026-12-11-provider-master-plan.md"
        subs = ["2026-12-11-provider-sub-01-first-plan.md", "2026-12-11-provider-sub-02-second-longer-name-plan.md"]
        (tree_repo / "docs" / "plans" / master).write_text(
            "# Master Plan: Provider\n\n## Sub-plans\n\n" + "".join(
                f"### Sub-plan {n}: Part {n}\n- **Plan:** [{f}]({f})\n- **Status:** [ ]\n"
                f"- **Depends on:** none\n- **Gate:** `true`\n\n" for n, f in enumerate(subs, 1)))
        for f in subs:
            (tree_repo / "docs" / "plans" / f).write_text(
                PLAN.replace("\n", f"\n\nMaster: [{master}]({master})\n", 1))
        subprocess.run(GIT + ["add", "-A"], cwd=tree_repo, check=True)
        subprocess.run(GIT + ["commit", "-q", "-m", "plans"], cwd=tree_repo, check=True)
        replies, _ = converse([init, read(tree_repo)], home=tmp)
        t = tree(replies[2]) if 2 in replies and "result" in replies[2] else None
        shown = [texts(r) for r in (t or {}).get("children") or []]
        want = re.sub(r"\x1b\[[0-9;]*m", "", renderer(tree_repo)).splitlines()
        starts = {line.index("\u2590") for line in shown if "\u2590" in line}
        check("a master's sub-plans sit under it with tree glyphs, every bar on one column",
              shown == want and len(shown) == 3 and shown[1].startswith("\u251c\u2500 \u2699 ")
              and shown[2].startswith("\u2514\u2500 \u2699 ") and len(starts) == 1
              and all(re.search("\u2590[\u2588\u2591]{20}\u258c", line) for line in shown),
              f"rows {shown!r}, status line {want!r}")

        empty = tmp / "empty"
        empty.mkdir()
        subprocess.run(["git", "init", "-q", "--template=", str(empty)], check=True)
        replies, _ = converse([init, read(empty)])
        check("a project with no plan gets a null tree",
              2 in replies and replies[2].get("result") is not None and tree(replies[2]) is None,
              f"reply {replies.get(2)!r}")

        views_before = views()
        converse([init, read(empty)])
        check("a read for a project with no plan and no view writes none", views() == views_before,
              f"{views()} after {views_before}")
        replies, _ = converse([init, call("plan_view", {"cwd": str(empty)})])
        new = [v for v in views() if v not in views_before]
        said = "".join(c.get("text", "") for c in (replies[2].get("result") or {}).get("content", []))
        check("plan_view writes the project's view and returns its path and a Markdown link to it",
              len(new) == 1 and said.splitlines()[:1] == [str(new[0])] and f"[plan-view.md]({new[0]})" in said
              and new[0].read_text().startswith("No plan in flight.") and not replies[2]["result"].get("isError"),
              f"new {new}, reply {replies.get(2)!r}")
        if new:
            new[0].write_text("old")
            converse([init, read(empty)])
            check("once a project has a view, a read with no plan keeps it current",
                  new[0].read_text().startswith("No plan in flight."), new[0].read_text())
        bad = [converse([init, call("plan_view", a)])[0].get(2, {}) for a in
               ({"cwd": str(tmp / "gone")}, {"cwd": "relative"}, {}, {"cwd": 3})]
        check("plan_view on a folder that is not there says so as a tool error",
              all((r.get("result") or {}).get("isError") is True for r in bad), f"{bad!r}")
        spaced = tmp / "a cache (1)"
        os.environ["XDG_CACHE_HOME"] = str(spaced)
        replies, _ = converse([init, call("plan_view", {"cwd": str(empty)})])
        os.environ["XDG_CACHE_HOME"] = str(CACHE)
        said = "".join(c.get("text", "") for c in (replies[2].get("result") or {}).get("content", []))
        check("a path with spaces makes a link that still parses", f"[plan-view.md](<{spaced}/" in said, said)

        # A run in a linked worktree, watched from the folder the session was started in.
        base, wt = tmp / "base", tmp / "base-run"
        (base / "docs" / "plans").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "--template=", "-b", "main", str(base)], check=True)
        (base / ".gitignore").write_text(".claude/\n")
        (base / "docs" / "plans" / "2026-12-11-tree-plan.md").write_text(PLAN)
        subprocess.run(GIT + ["add", "-A"], cwd=base, check=True)
        subprocess.run(GIT + ["commit", "-q", "-m", "plan"], cwd=base, check=True)
        subprocess.run(GIT + ["worktree", "add", "-q", "-b", "run", str(wt)], cwd=base, check=True)
        for rev, op, payload in ((0, "init", {"plan": "docs/plans/2026-12-11-tree-plan.md", "source": "test",
                                              "scope": "plan"}),
                                 (1, "transition", {"phase": "task", "stage": 1, "task": "1.2", "task_desc": "Second"})):
            subprocess.run([sys.executable, str(PLAN_STATE), op, "--repo", str(wt), "--expected-revision", str(rev),
                            "--operation-id", op], input=json.dumps(payload), capture_output=True, text=True, check=True)
        replies, _ = converse([init, call("plan_view", {"cwd": str(base)})], home=tmp)
        said = "".join(c.get("text", "") for c in (replies[2].get("result") or {}).get("content", []))
        linked = Path(said.splitlines()[0]) if said.startswith("/") else tmp / "none"
        was = linked.read_text() if linked.is_file() else ""
        ticked = wt / "docs" / "plans" / "2026-12-11-tree-plan.md"
        ticked.write_text(PLAN.replace("[ ]", "[x]", 1))
        converse([init, read(base)], home=tmp)
        now = linked.read_text() if linked.is_file() else ""
        check("called with the session's folder, plan_view links the file the status line keeps current",
              "- **▶ ○ 1.2 Second**" in was and "✔ 1.2 Second" in now, f"was {was!r}, now {now!r}")
        told = tools[1]["description"] + tools[1]["inputSchema"]["properties"]["cwd"]["description"] if len(tools) > 1 else ""
        check("the tool says which folder to pass, and that open_in_codex shows the file when the user asks",
              "session was started in" in told and "worktree" in told and "open_in_codex" in told
              and "open_in_codex" in said, f"{told!r}, result {said!r}")

        # Codex's own line comes first, as Codex drew it; the bar follows.
        replies, _ = converse([init, read(repo, snapshot=SNAPSHOT)], home=tmp)
        t = tree(replies[2]) if 2 in replies and "result" in replies[2] else None
        kids = (t or {}).get("children") or []
        want = ("GPT-6.3-Astra high · ~/repo · run · Ready · Workspace · Ask for approval"
                " · Context 0% used · 5h 58% left · weekly 93% left")
        check("Codex's items come first, in Codex's words, then the bar",
              isinstance(t, dict) and t.get("type") == "col" and len(kids) == 2
              and texts(kids[0]) == want and "1/2 (50%)" in texts(kids[1]),
              f"tree {t!r}")
        colours = [(c.get("props") or {}).get("color") for c in (kids[0].get("children") if kids else [])
                   if isinstance(c, dict)]
        check("each item takes Codex's colour slot",
              colours == ["status-model", "status-path", "status-branch", "status-state",
                          "status-mode", "status-mode", "status-usage", "status-limit",
                          "status-limit"],
              f"colours {colours!r}")

        replies, _ = converse([init, read(empty, snapshot=SNAPSHOT)])
        t = tree(replies[2]) if 2 in replies and "result" in replies[2] else None
        check("a project with no plan keeps Codex's line",
              isinstance(t, dict) and len(t.get("children") or []) == 1
              and texts(t).startswith("GPT-6.3-Astra high · ") and "█" not in texts(t),
              f"tree {t!r}")

        # branch-changes counts the branch's commits since main, not the working tree.
        bc = tmp / "bc"
        bc.mkdir()
        subprocess.run(["git", "init", "-q", "--template=", "-b", "main", str(bc)], check=True)
        (bc / "f").write_text("1\n2\n3\n")
        subprocess.run(GIT + ["add", "-A"], cwd=bc, check=True)
        subprocess.run(GIT + ["commit", "-q", "-m", "a"], cwd=bc, check=True)
        only = {"config": {"statusline_items": ["git-branch", "branch-changes"]}}
        replies, _ = converse([init, read(bc, snapshot=only)])
        on_main = texts(tree(replies[2])) if 2 in replies else None
        subprocess.run(GIT + ["checkout", "-q", "-b", "fx"], cwd=bc, check=True)
        (bc / "f").write_text("1\n2\nX\n4\n5\n")
        subprocess.run(GIT + ["commit", "-q", "-am", "b"], cwd=bc, check=True)
        (bc / "f").write_text("1\n2\nX\n4\n5\n6\n7\n")
        replies, _ = converse([init, read(bc, snapshot=only)])
        on_fx = texts(tree(replies[2])) if 2 in replies else None
        check("branch-changes reads as Codex's",
              on_main == "main · No changes" and on_fx == "fx · +3 -1",
              f"on main {on_main!r}, on fx {on_fx!r}")

        modes = []
        for approval in ({"policy": "on-request", "reviewer": "auto-review"},
                         {"policy": "never", "reviewer": "user"}):
            snap = {"config": {"statusline_items": ["approval-mode", "task-progress", "no-such-item"]},
                    "thread": {"approval": approval}}
            replies, _ = converse([init, read(empty, snapshot=snap)])
            modes.append(texts(tree(replies[2])) if 2 in replies else None)
        check("approval-mode reads as Codex's; an item it cannot draw is left out",
              modes == ["Approve for me", "never"], f"drew {modes!r}")

        mod = load_provider()
        mod.document_for = lambda cwd: {"groups": [{"name": f"plan {i}", "done": 1, "total": 2,
                                                    "tail": "· S1 · T1.2 Second"} for i in range(40)]}
        many = dict(SNAPSHOT, config={"statusline_items": [i for i in ITEMS] * 3})
        many["thread"] = dict(SNAPSHOT["thread"], workspace={"cwd": str(repo)})
        many["app"] = {"cli_version": "0.178.0"}
        t = mod.render(many)
        n = mod.node_count(t)
        check("forty plans under a long item line stay inside Codex's 256 nodes",
              n <= 256 and texts(t["children"][-1]).endswith("more plans"),
              f"{n} nodes, last row {texts(t['children'][-1])!r}")

        replies, _ = converse([init, read(repo, version=None, rid=2), read(repo, version="0.177.3", rid=3)])
        a = tree(replies[2]) if 2 in replies else None
        b = tree(replies[3]) if 3 in replies else None
        check("an unknown or older client version gets a literal string",
              isinstance(a, str) and isinstance(b, str) and "0.178.0" in a,
              f"no version -> {a!r}, 0.177.3 -> {b!r}")

    print(f"assertions run ({len(RAN)})")
    for n in RAN:
        print(f"  - {n}")
    if FAILURES:
        print("\nFAILURES:", file=sys.stderr)
        for f in FAILURES:
            print(f"  ✗ {f}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
