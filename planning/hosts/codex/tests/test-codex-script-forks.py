#!/usr/bin/env python3
"""The Codex script forks and hook wiring, from the Codex build.

  context-usage.py  reads a Codex session rollout: `now` is the last token_count row's
                    input tokens and the window its model_context_window; a rollout with
                    no token_count row is verdict `unknown`, never a guess; `limit` is where
                    Codex compacts, and every percentage is of it
  plan-progress.py  core's file, renderer included (3.0.0 removed the fork): a payload
                    naming a folder with no plan prints nothing; the budget check
                    refuses a hand-written legacy round
  hooks.json        wires exactly Stop and SessionStart to files the build ships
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

# What this suite makes, and what the programs it starts leave in the temporary folder,
# goes in one folder that is removed at exit.
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp()
atexit.register(shutil.rmtree, tempfile.tempdir, ignore_errors=True)

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
FAILS = []


def check(ok, msg):
    print(f"{'ok  ' if ok else 'FAIL'} {msg}")
    if not ok:
        FAILS.append(msg)


tmp = tempfile.mkdtemp(prefix="codex-forks-test-")
os.environ["CODEX_HOME"] = os.path.join(tmp, "codex-home")      # never the real one
os.makedirs(os.environ["CODEX_HOME"])
try:
    out = os.path.join(tmp, "out")
    subprocess.run([sys.executable, os.path.join(REPO, "build", "build.py"), "--host", "codex",
                    "--no-lock-check", "--out", out], cwd=REPO, check=True, capture_output=True)
    scripts = os.path.join(out, "skills", "executing-plans", "scripts")
    repo = os.path.join(tmp, "repo")
    os.makedirs(os.path.join(repo, ".claude"))
    subprocess.run(["git", "init", "-q", "--template=", repo], check=True)

    rollout = os.path.join(tmp, "rollout.jsonl")
    rows = [{"type": "session_meta", "payload": {"id": "thread-1", "cwd": repo}}]
    for n in (120000, 450000):
        rows.append({"type": "event_msg", "payload": {"type": "token_count", "info": {
            "last_token_usage": {"input_tokens": n}, "model_context_window": 1000000}}})
    with open(rollout, "w") as fh:
        fh.write("\n".join(json.dumps(r) for r in rows) + "\n")
    r = subprocess.run([sys.executable, os.path.join(scripts, "context-usage.py"), "--transcript",
                        rollout], cwd=repo, capture_output=True, text=True)
    check("now=450000" in r.stdout and "window=1000000" in r.stdout,
          f"context-usage reads the last token_count row ({r.stdout.strip()[-160:]})")
    # No --plan, as the trunk runs it after a gate commit: the run state names the plan.
    fixture_plan = os.path.join(REPO, "core", "skills", "executing-plans", "tests", "fixtures",
                                "context-usage", "plan.md")
    staged = os.path.join(tmp, "staged-rollout.jsonl")
    green = {"type": "event_msg", "payload": {"type": "item_completed", "item": {
        "type": "CommandExecution", "status": "completed",
        "command": ["bash", "-lc", 'git commit -m "Stage 1 green"']}}}
    with open(staged, "w") as fh:
        fh.write("\n".join(json.dumps(x) for x in [rows[0], rows[1], green, rows[2]]) + "\n")
    def disjoint_now():
        r = subprocess.run([sys.executable, os.path.join(scripts, "context-usage.py"), "--transcript",
                            staged, "--next-stage", "3", "--format", "json"], cwd=repo,
                           capture_output=True, text=True)
        try:
            return json.loads(r.stdout).get("disjoint")
        except ValueError:
            return r.stdout + r.stderr
    check(disjoint_now() is None, "no --plan and no run state: disjoint null")
    state = os.path.join(repo, ".claude", "plan-progress.json")
    with open(state, "w") as fh:
        json.dump({"plan": fixture_plan}, fh)
    got = disjoint_now()
    check(got is True, f"no --plan: the run state's plan decides Stage 3's disjointness (got {got!r})")
    os.remove(state)
    # The limit: the window unless --limit sets it; a first stage hands off above 80% of it.
    def reading(path, *extra):
        r = subprocess.run([sys.executable, os.path.join(scripts, "context-usage.py"), "--transcript",
                            path, "--format", "json", *extra], cwd=repo, capture_output=True, text=True)
        try:
            return json.loads(r.stdout)
        except ValueError:
            return {"_raw": r.stdout + r.stderr}
    for path, want in ((rollout, "continue"), (staged, "continue")):
        d = reading(path)
        check(d.get("limit") == d.get("window") == 1000000 and d.get("limit_source") == "window"
              and d.get("verdict") == want,
              f"no --limit: limit is the window, the verdict stays {want} ({d.get('limit')}, "
              f"{d.get('limit_source')}, {d.get('verdict')})")
    d = reading(rollout, "--limit", "600000")
    check(d.get("pct") == 75.0 and d.get("limit_source") == "flag" and d.get("window") == 1000000
          and d.get("verdict") == "continue", f"--limit moves pct: 450000 of 600000 is 75% ({d})")
    d = reading(rollout, "--limit", "529412")
    check(d.get("pct") == 85.0 and d.get("verdict") == "handoff"
          and "rule first stage ceiling" in d.get("reason", ""),
          f"a first stage at 85% of the limit hands off ({d.get('verdict')}: {d.get('reason')})")
    costed = os.path.join(tmp, "costed-rollout.jsonl")
    def count(n):
        return {"type": "event_msg", "payload": {"type": "token_count", "info": {
            "last_token_usage": {"input_tokens": n}, "model_context_window": 1000000}}}
    with open(costed, "w") as fh:
        fh.write("\n".join(json.dumps(x) for x in
                           [rows[0], count(100000), count(150000), green, count(160000)]) + "\n")
    d = reading(costed, "--limit", "220000")
    check(d.get("last_stage_cost") == 50000 and d.get("pct") == 72.7 and d.get("projected_pct") == 95.4
          and d.get("verdict") == "handoff",
          f"the projection is of the limit too: 72.7% + 50000 of 220000 is over 90% "
          f"({d.get('last_stage_cost')}, {d.get('projected_pct')}, {d.get('verdict')})")
    d = reading(costed)
    check(d.get("projected_pct") == 21.0 and d.get("verdict") == "continue",
          f"and of the window with no --limit ({d.get('projected_pct')}, {d.get('verdict')})")
    # Where Codex compacts. `model_context_window` in a rollout is 95% of the model's window.
    home = os.environ["CODEX_HOME"]
    def model(name, window, **more):
        return {"slug": name, "context_window": window, "effective_context_window_percent": 95, **more}
    def cache(*models):
        with open(os.path.join(home, "models_cache.json"), "w") as fh:
            json.dump({"models": list(models)}, fh)
    def config(text):
        with open(os.path.join(home, "config.toml"), "w") as fh:
            fh.write(text)
    def on(name):
        return {"type": "turn_context", "payload": {"model": name}}
    def ctx(n, window=475000):
        return {"type": "event_msg", "payload": {"type": "token_count", "info": {
            "last_token_usage": {"input_tokens": n}, "model_context_window": window}}}
    turn = {"type": "event_msg", "payload": {"type": "task_started"}}
    compacted = {"type": "compacted", "payload": {"message": ""}}
    def limit(label, want, *body, args=(), verdict=None):
        path = os.path.join(tmp, "limit-rollout.jsonl")
        with open(path, "w") as fh:
            fh.write("\n".join(json.dumps(x) for x in [rows[0], turn, *body]) + "\n")
        d = reading(path, *args)
        got = (d.get("limit"), d.get("limit_source"))
        check(got == want and (verdict is None or d.get("verdict") == verdict[0] and verdict[1] in d.get("reason", "")),
              f"{label}: limit={want[0]} limit_source={want[1]} {verdict or ''} "
              f"(got {got}, {d.get('verdict')}: {d.get('reason') or d})")
    cache(model("gpt-9-sol", 500000), model("gpt-9-astra", 272000), model("gpt-9-low", 500000, auto_compact_token_limit=200000))
    sol = on("gpt-9-sol")
    limit("a 500,000-token model, no config", (450000, "model-default"), sol, ctx(100000), verdict=("continue", "first stage"))
    limit("a 272,000-token model", (244800, "model-default"), on("gpt-9-astra"), ctx(100000, 258400))
    limit("a model with a limit of its own", (200000, "model-default"), on("gpt-9-low"), ctx(100000))
    limit("a window set in the config is the one the rollout records", (270000, "model-default"), sol, ctx(100000, 285000))
    limit("a model the list does not have", (475000, "window"), on("gpt-9-new"), ctx(100000))
    limit("94.2% of the window, no green commit", (450000, "model-default"), sol, ctx(447351),
          verdict=("handoff", "first stage ceiling"))
    limit("a 180,000-token stage still fits", (450000, "model-default"), sol, ctx(10000), ctx(190000), green, ctx(200000),
          verdict=("continue", "projected 84.4%"))
    limit("a 180,000-token stage no longer fits", (450000, "model-default"), sol, ctx(60000), ctx(240000), green, ctx(240000),
          verdict=("handoff", "projects 93.3%"))
    config("model_auto_compact_token_limit = 300000\n")
    limit("a limit in config.toml", (300000, "config"), sol, ctx(100000))
    limit("--limit wins over it", (111000, "flag"), sol, ctx(100000), args=("--limit", "111000"))
    limit("with a model the list does not have", (300000, "config"), on("gpt-9-new"), ctx(100000))
    config("model_auto_compact_token_limit = 480000\n")
    limit("Codex caps a configured limit at 90% of the model's window", (450000, "config"), sol, ctx(100000))
    config("model_auto_compact_token_limit = 1000000\n")
    limit("nor above 90% for a model the list does not have", (450000, "config"), on("gpt-9-new"), ctx(100000))
    for bad in ("model_auto_compact_token_limit = true\n", "a = " + "[" * 100000, "model_auto_compact_token_limit = 0\n", "not toml [",
                "[other]\nmodel_auto_compact_token_limit = 300000\n"):
        config(bad)
        limit(f"config.toml holds {bad[:50]!r}", (450000, "model-default"), sol, ctx(100000))
    grown = [sol, ctx(300000), ctx(448000), compacted, ctx(0), ctx(60000)]
    limit("a compaction seen in this session", (448000, "observed"), *grown)
    config("model_auto_compact_token_limit = 300000\n")
    limit("it wins over the config", (448000, "observed"), *grown)
    config("")
    limit("/compact by hand is its own turn, and is not the limit", (450000, "model-default"),
          sol, ctx(80000), ctx(90000), turn, compacted, ctx(20000))
    limit("a turn that began over the limit says nothing exact", (450000, "model-default"),
          sol, ctx(80000), turn, ctx(490000), compacted, ctx(20000))
    limit("a compaction on a model with another window is not this one's", (450000, "model-default"),
          on("gpt-9-astra"), ctx(200000, 258400), ctx(244000, 258400), compacted, sol, ctx(20000))
    limit("a compaction on another model of the same window is not this one's", (200000, "model-default"),
          *grown, on("gpt-9-low"), ctx(70000))
    limit("a later /compact does not hide the one seen", (448000, "observed"), *grown, turn, compacted, ctx(20000))
    for broken in ("{", '{"models": 3}', '{"models": [3, {"slug": "gpt-9-sol", "context_window": "many"}]}'):
        with open(os.path.join(home, "models_cache.json"), "w") as fh:
            fh.write(broken)
        limit(f"a model list that reads {broken[:14]!r}", (475000, "window"), sol, ctx(100000))
    # The two numbers: HANDOFF_PCT rules the context now, FIT_PCT now plus the next stage.
    spec = importlib.util.spec_from_file_location("cu", os.path.join(scripts, "context-usage.py"))
    cu_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cu_mod)
    base = {"now": 40, "window": 100, "window_source": "w", "limit": 100, "limit_source": "flag",
            "pct": 40.0, "projected_pct": 70.0, "last_stage_cost": 30}
    check((cu_mod.HANDOFF_PCT, cu_mod.FIT_PCT) == (80.0, 90.0),
          f"above 80% no stage starts, above 90% none may end ({cu_mod.HANDOFF_PCT}, {cu_mod.FIT_PCT})")
    cu_mod.HANDOFF_PCT, cu_mod.FIT_PCT = 50.0, 90.0
    fits = cu_mod.verdict(dict(base))[0]
    cu_mod.HANDOFF_PCT = 30.0
    over = cu_mod.verdict(dict(base))[0]
    check((fits, over) == ("continue", "handoff"),
          f"the projection is held to FIT_PCT, the context to HANDOFF_PCT ({fits}, {over})")
    with open(rollout, "w") as fh:
        fh.write(json.dumps(rows[0]) + "\n")
    r = subprocess.run([sys.executable, os.path.join(scripts, "context-usage.py"), "--transcript",
                        rollout], cwd=repo, capture_output=True, text=True)
    check("verdict=unknown" in r.stdout, f"a rollout with no token_count row is unknown "
          f"({r.stdout.strip()[-120:]})")

    # The cross-repository boundary rule, through the fork, which has its own copy of it.
    def git_root(name):
        root = os.path.join(tmp, name)
        subprocess.run(["git", "init", "-q", "--template=", "-b", "feature", root], check=True)
        subprocess.run(["git", "-C", root, "-c", "user.name=t", "-c", "user.email=t@t", "-c",
                        "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", "commit", "-q",
                        "--allow-empty", "-m", "t"], check=True)
        return root
    alder, birch = git_root("alder"), git_root("birch")
    records = os.path.join(tmp, "records")
    os.makedirs(records)
    def write(name, text):
        with open(os.path.join(records, name), "w") as fh:
            fh.write(text)
    write("m-master-plan.md",
          "# Master Plan: m\n## Sub-plans\n"
          "### Sub-plan 1: A\n- **Status:** [x]\n- **Plan:** ./one-plan.md\n"
          "- **Depends on:** none\n**Gate:**\n- [x] done\n"
          "### Sub-plan 2: B\n- **Status:** [ ]\n- **Plan:** ./two-plan.md\n"
          "- **Depends on:** Sub-plan 1\n**Gate:**\n- [ ] later\n")
    write("one-plan.md",
          f"# Project Plan: one\nMaster: ./m-master-plan.md\nExecution root: `{alder}`\n"
          "Execution branch: `feature`\n## Stage 1: W\n### Task 1.1: W\n- **Status:** [x]\n"
          "### Stage 1 Gate\n- [x] done\n**Completed:** 2026-10-31 — done\n")
    write("two-plan.md",
          f"# Project Plan: two\nMaster: ./m-master-plan.md\nExecution root: `{birch}`\n"
          "Execution branch: `feature`\n## Stage 1: W\n### Task 1.1: W\n- **Status:** [ ]\n"
          "### Stage 1 Gate\n- [ ] later\n")
    with open(rollout, "w") as fh:
        fh.write("\n".join(json.dumps(x) for x in
                           [dict(rows[0], payload={"id": "thread-1", "cwd": alder}), rows[1]]) + "\n")
    def boundary(versions, *more):
        env = {k: v for k, v in os.environ.items() if k != "PLANNING_HANDOFF_VERSIONS"}
        if versions:
            env["PLANNING_HANDOFF_VERSIONS"] = versions
        return subprocess.run([sys.executable, os.path.join(scripts, "context-usage.py"),
                               "--transcript", rollout, "--sub-plan-boundary", *more], cwd=alder,
                              capture_output=True, text=True, env=env)
    one = os.path.join(records, "one-plan.md")
    r = boundary("1,2", "--plan", one)
    check("verdict=handoff" in r.stdout and birch in r.stdout,
          f"Codex: next sub-plan in another root at 12% -> handoff ({r.stdout.strip()[-160:]})")
    r = boundary("1", "--plan", one)
    check("verdict=continue" in r.stdout,
          f"Codex: no version 2 reader -> the floor rules ({r.stdout.strip()[-160:]})")
    r = boundary("1,2")
    check("verdict=continue" in r.stdout and "was not checked" in r.stdout,
          f"Codex: --plan omitted -> the floor rules and says so ({r.stdout.strip()[-200:]})")
    kept = {n: open(os.path.join(records, n)).read() for n in ("m-master-plan.md", "two-plan.md")}
    r = boundary("1,2", "--window", "20000", "--plan", one)
    check("verdict=handoff" in r.stdout, f"Codex: a sub-plan is left, over the floor -> handoff ({r.stdout.strip()[-160:]})")
    for name, text in kept.items():
        write(name, text.replace("[ ]", "[x]") + ("" if "master" in name else "**Completed:** 2026-10-31 — done\n"))
    r = boundary("1,2", "--window", "20000", "--plan", one)
    check("verdict=continue" in r.stdout and "no sub-plan left; master close-out owed" in r.stdout,
          f"Codex: no sub-plan left, over the floor -> continue, the master is owed ({r.stdout.strip()[-200:]})")
    for name, text in kept.items():
        write(name, text)
    os.remove(os.path.join(scripts, "handoff_destination.py"))
    r = boundary("1,2", "--plan", one)
    check(r.returncode == 0 and "verdict=continue" in r.stdout
          and "cannot check the next sub-plan" in r.stderr,
          f"Codex: a helper that cannot load -> exit 0, said on stderr ({r.returncode})")

    pp = os.path.join(scripts, "plan-progress.py")
    with open(pp, "rb") as fh, open(os.path.join(
            REPO, "core", "skills", "executing-plans", "scripts", "plan-progress.py"), "rb") as core:
        check(fh.read() == core.read(), "the Codex build ships core's plan-progress.py, no fork")
    empty = tempfile.mkdtemp(prefix="codex-forks-noplan-")
    r = subprocess.run([sys.executable, pp], cwd=empty, input=json.dumps({"cwd": empty}),
                       capture_output=True, text=True, timeout=30)
    check(r.returncode == 0 and r.stdout == "",
          f"its renderer prints nothing for a folder with no plan ({r.returncode} {r.stdout!r})")

    with open(os.path.join(repo, "p-plan.md"), "w") as fh:
        fh.write("# Project Plan: p\n")

    def budget(**extra):
        with open(os.path.join(repo, ".claude", "plan-progress.json"), "w") as fh:
            json.dump({"plan": "p-plan.md", "phase": "gate", "stage": 1,
                       "updated": "2099-01-01T00:00:00Z", **extra}, fh)
        return subprocess.run([sys.executable, pp, "--budget-check"], cwd=repo,
                              capture_output=True, text=True)

    # Core's owned-state protocol refuses a hand-written legacy round, and the fork keeps
    # that check byte-identical: a remediation round is recorded through plan-state.py.
    # The positive control is an idle legacy state, which stays readable (exit 0), so an
    # exit 3 below is the refusal itself, not a fork that cannot run at all.
    r = budget()
    check(r.returncode == 0, f"the budget check reads an idle legacy state ({r.returncode} "
          f"{r.stderr.strip()[-120:]})")
    r = budget(remediation_round=1)
    check(r.returncode == 3 and "legacy round requires evidenced migration" in r.stderr,
          f"the budget check refuses a hand-written legacy round, as core does "
          f"({r.returncode} {r.stderr.strip()[-120:]})")

    with open(os.path.join(out, "hooks", "hooks.json")) as fh:
        hooks = json.load(fh)["hooks"]
    check(set(hooks) == {"Stop", "SessionStart"}, f"hooks.json wires the two events ({sorted(hooks)})")
    named = [re.search(r"\$\{PLUGIN_ROOT\}/(\S+?)\"", h["command"]).group(1)
             for ev in hooks.values() for m in ev for h in m["hooks"]]
    check(all(os.path.isfile(os.path.join(out, n)) for n in named),
          f"every hook command names a file the build ships ({named})")
finally:
    shutil.rmtree(tmp)

print(f"\n{'FAIL' if FAILS else 'OK'}: {len(FAILS)} failure(s)")
sys.exit(1 if FAILS else 0)
