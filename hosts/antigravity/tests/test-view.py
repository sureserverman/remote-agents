#!/usr/bin/env python3
"""Status-line renderer, installer and static plan-view suite for Antigravity.

    python3 hosts/antigravity/tests/test-view.py
"""
import datetime
import importlib.util
import json
import os
import re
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
OUT = REPO / "plugins" / "antigravity" / "planning"
STATUS = OUT / "scripts" / "statusline.py"
INSTALL = OUT / "scripts" / "statusline-install.py"
VIEW = OUT / "scripts" / "plan-view.py"
PLAN_STATE = OUT / "skills" / "executing-plans" / "scripts" / "plan-state.py"
FAILS = []
ANSI = re.compile(r"\x1b\[[0-9;]*m")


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


def make_repo(root, plan_name="plan.md", tasks=("open", "open"), text="", master=False):
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--template=", "-b", "run", str(root)], check=True)
    git(root, "commit", "-q", "--allow-empty", "-m", "base")
    marks = {"open": " ", "done": "x", "blocked": "~"}
    body = f"# Project Plan: {plan_name}\n"
    if master:
        body += "Master: ./m-master-plan.md\n"
    body += f"\n## Stage 1: Work{text}\n"
    for i, state in enumerate(tasks, 1):
        body += f"### Task 1.{i}: task{i}\n- **Status:** [{marks[state]}]\n"
    body += "\n### Stage 1 Gate\n- [x] `true`\n"
    if master:
        plans = root / "docs" / "plans"
        plans.mkdir(parents=True)
        sub_name = "2026-08-02-alpha-sub-01-foundation-plan.md"
        (plans / "2026-08-01-alpha-master-plan.md").write_text(
            "# Master Plan: M\n\n## Sub-plans\n\n### Sub-plan 1: sub\n"
            "- **Status:** [x]\n- **Plan:** ./" + sub_name + "\n"
            "- **Depends on:** none\n**Gate:**\n- [ ] `true`\n")
        plan = plans / sub_name
        sub_body = body.replace("Master: ./m-master-plan.md",
                                "Master: ./2026-08-01-alpha-master-plan.md")
        sub_body = sub_body.replace("# Project Plan: " + plan_name + "\n",
                                    "# Project Plan: sub\nDate: 2026-08-02\n")
        plan.write_text(sub_body)
        plan_field = "docs/plans/" + sub_name
    else:
        plan = root / plan_name
        plan.write_text(body)
        plan_field = plan.name
    ps(root, "init", 0, "init-1", {"plan": plan_field, "source": "test", "scope": "plan"})
    ps(root, "transition", 1, "tr-1", {"phase": "task", "stage": 1, "task": "1.1",
                                       "task_desc": "task1"})
    return root, plan


def status(repo, args=(), env=None, timeout=10):
    e = {k: v for k, v in os.environ.items() if not k.startswith("STAGED_PLANNING")}
    e["PYTHONDONTWRITEBYTECODE"] = "1"
    e.update(env or {})
    return subprocess.run([sys.executable, "-B", str(STATUS), *args],
                          input=json.dumps({"cwd": str(repo)}), capture_output=True,
                          text=True, cwd=repo, env=e, timeout=timeout)


def inst(args, env=None):
    e = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    e.update(env or {})
    return subprocess.run([sys.executable, "-B", str(INSTALL), *args],
                          capture_output=True, text=True, env=e, timeout=30)


def main():
    for p in (STATUS, INSTALL, VIEW, PLAN_STATE):
        check(f"{p.name} ships in the built plugin", p.is_file(), str(p))
    if FAILS:
        return 1
    suite_tmp = Path(tempfile.mkdtemp(prefix="view-suite-"))
    os.environ["TMPDIR"] = str(suite_tmp)
    try:
        return run_cases()
    finally:
        os.environ.pop("TMPDIR", None)
        shutil.rmtree(suite_tmp, ignore_errors=True)


def run_cases():

    # 1. Row snapshots: 0/2, 1/2, 2/2 and blocked state.
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        for tick in (0, 1, 2):
            states = tuple("done" if i < tick else "open" for i in range(2))
            repo, plan = make_repo(t / f"snap-{tick}", tasks=states)
            out = ANSI.sub("", status(repo).stdout)
            check(f"row snapshot tracks {tick}/2",
                  f"{tick}/2" in out and "⚙" in out, out)
        repo, plan = make_repo(t / "blocked", tasks=("open", "open"))
        ps(repo, "set-blocker", 2, "bl-1", {
            "disposition": "awaiting_owner_decision", "prevented_operation": "next task",
            "evidence": "needs owner", "dependency": "answer", "remaining_work": ["1.2"]})
        out = ANSI.sub("", status(repo).stdout)
        check("blocked row shows the blocked state and 0/2", "blocked" in out and "0/2" in out, out)

        # master + sub-plan rows.
        mrepo, _ = make_repo(t / "master", master=True)
        mout = ANSI.sub("", status(mrepo).stdout)
        check("master and sub-plan rows both render", len(mout.splitlines()) >= 2
              and "master" in mout and "sub" in mout, mout)

        # finished run yields no bar.
        frepo = t / "finished"
        frepo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "--template=", "-b", "run", str(frepo)], check=True)
        git(frepo, "commit", "-q", "--allow-empty", "-m", "base")
        (frepo / "fin-plan.md").write_text(
            "# Project Plan: done\n\n## Stage 1: Work\n### Task 1.1: first\n"
            "- **Status:** [x]\n\n### Stage 1 Gate\n- [x] `true`\n\n"
            "**Completed:** 2026-12-26 — test\n")
        ps(frepo, "init", 0, "init-1", {"plan": "fin-plan.md", "source": "test", "scope": "plan"})
        ps(frepo, "transition", 1, "tr-1", {"phase": "task", "stage": 1, "task": "1.1",
                                            "task_desc": "first"})
        ps(frepo, "finish", 2, "fin-1", {"evidence": "closed"})
        check("a finished run renders no row", status(frepo).stdout.strip() == "",
              status(frepo).stdout)

        # no run: no output and exit 0.
        norepo = t / "norepo"
        norepo.mkdir()
        out = status(norepo)
        check("no run prints nothing and exits 0", out.returncode == 0 and out.stdout == "",
              (out.returncode, out.stdout))

        # two worktrees select by payload cwd.
        main_repo, _ = make_repo(t / "main", plan_name="alpha-plan.md")
        wt = t / "beta-wt"
        git(main_repo, "worktree", "add", "-q", "-b", "beta", str(wt))
        (wt / "beta-plan.md").write_text(
            "# Project Plan: beta\n\n## Stage 1: Work\n### Task 1.1: beta task\n"
            "- **Status:** [ ]\n")
        ps(wt, "init", 0, "init-1", {"plan": "beta-plan.md", "source": "test", "scope": "plan"})
        ps(wt, "transition", 1, "tr-1", {"phase": "task", "stage": 1, "task": "1.1",
                                          "task_desc": "beta task"})
        aout = ANSI.sub("", status(main_repo).stdout)
        bout = ANSI.sub("", status(wt).stdout)
        check("worktree selection follows payload cwd",
              "alpha" in aout and "beta" not in aout and "beta" in bout and "alpha" not in bout,
              (aout, bout))

        # resize / bounds: narrow bytes and lines bound output.
        bout2 = status(repo, ["--max-lines", "1", "--max-bytes", "60"]).stdout
        check("bounded multiline output respects max-lines and max-bytes",
              len(bout2.splitlines()) <= 1 and len(bout2.encode()) <= 61,
              repr(bout2))

        # slow resolver fails safe within timeout and prints no noise.
        slow_cfg = t / "slow.yaml"
        slow_cfg.write_text("records_resolver:\n  - python3\n  - -c\n"
                            "  - 'import time; time.sleep(30)'\n")
        start = time.monotonic()
        slow = status(repo, env={"STAGED_PLANNING_CONFIG": str(slow_cfg)}, timeout=8)
        elapsed = time.monotonic() - start
        check("a slow resolver is bounded and returns no noise",
              slow.returncode == 0 and elapsed < 6 and "Traceback" not in slow.stderr,
              (elapsed, slow.stdout, slow.stderr))

        # 2. plan-view static detail + missing interactivity + routes.
        view = subprocess.run([sys.executable, "-B", str(VIEW), "--cwd", str(repo)],
                              capture_output=True, text=True, timeout=15)
        vout = ANSI.sub("", view.stdout)
        check("plan-view prints stage, task, agent and the missing-interactivity note",
              view.returncode == 0 and "stage:" in vout and "task: 1.1 task1" in vout
              and "agent:" in vout and "interactivity:" in vout
              and "no documented plugin panel" in vout, vout)
        vj = subprocess.run([sys.executable, "-B", str(VIEW), "--cwd", str(repo), "--json"],
                            capture_output=True, text=True, timeout=15)
        vdoc = json.loads(vj.stdout) if vj.returncode == 0 else {}
        check("plan-view JSON reports static non-interactive mode and groups",
              vdoc.get("interactive") is False and isinstance(vdoc.get("model", {}).get("groups"), list),
              vj.stdout[:300])
        readme = (OUT / "README.md").read_text(encoding="utf-8")
        check("utility routes are documented without new command dirs",
              all(f"/{name}" in readme for name in ("backlog", "decisions", "project-maturity"))
              and not (OUT / "commands").exists())
        skills = sorted(p.parent.name for p in (OUT / "skills").glob("*/SKILL.md"))
        check("no extra or shadowing skill names", len(skills) == 11 and "plan-view" not in skills,
              skills)

    # 3. Settings installer: preview, idempotent enable, reversible removal.
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        settings = t / "settings.json"
        # preview missing settings does not write.
        p = inst(["--preview", "--settings", str(settings), "--json"])
        pdoc = json.loads(p.stdout) if p.stdout.strip() else {}
        check("preview reports install without writing", p.returncode == 0
              and pdoc.get("action") == "install" and not settings.exists(), p.stdout)
        # install missing settings with stack_with_default.
        r = inst(["--install", "--settings", str(settings), "--json"])
        doc = json.loads(settings.read_text()) if settings.exists() else {}
        sl = doc.get("statusLine", {})
        check("install writes stack_with_default and our command",
              r.returncode == 0 and sl.get("type") == "command"
              and sl.get("stack_with_default") is True and "statusline.py" in sl.get("command", ""),
              (r.stdout, r.stderr, doc))
        before = settings.read_bytes()
        r2 = inst(["--install", "--settings", str(settings), "--json"])
        check("enable is idempotent and byte-preserving",
              r2.returncode == 0 and json.loads(r2.stdout).get("action") == "unchanged"
              and settings.read_bytes() == before, r2.stdout)
        # unrelated keys preserved; later edit retained on removal.
        doc["definitelyUnrelated"] = {"keep": [1, 2, 3]}
        settings.write_text(json.dumps(doc, indent=2))
        r3 = inst(["--remove", "--settings", str(settings), "--json"])
        after = json.loads(settings.read_text())
        check("remove deletes only our statusLine and keeps unrelated values",
              r3.returncode == 0 and "statusLine" not in after
              and after.get("definitelyUnrelated") == {"keep": [1, 2, 3]}, after)

        # Uninstalling deletes the script the setting names, so the guides remove the bar
        # first; for someone who did not, the clone's own copy still can.
        gone = t / "installed"
        shutil.copytree(OUT, gone)
        late = t / "late.json"
        subprocess.run([sys.executable, "-B", str(gone / "scripts" / "statusline-install.py"),
                        "--install", "--settings", str(late)], capture_output=True, timeout=30)
        named = json.loads(late.read_text())["statusLine"]["command"]
        shutil.rmtree(gone)
        r = inst(["--remove", "--settings", str(late), "--json"])
        check("the clone's copy removes a bar whose installed plugin is already gone",
              str(gone) in named and r.returncode == 0
              and "statusLine" not in json.loads(late.read_text()), (named, r.stdout, r.stderr))
        for guide in (OUT / "README.md", REPO / "README.md", REPO / "docs" / "configuration.md",
                      REPO / "docs" / "workflows" / "host-workflows.md"):
            text = guide.read_text()
            first = text.find("statusline-install.py --remove")
            check(f"{guide.relative_to(REPO)} removes the bar before the first uninstall",
                  0 <= first < text.find("agy plugin uninstall planning"), first)

        # existing custom command: refused by default, chained explicitly, restored.
        custom = {"theme": "dark", "statusLine": {"type": "command", "command": "echo custom"}}
        settings.write_text(json.dumps(custom))
        orig = settings.read_bytes()
        r = inst(["--install", "--settings", str(settings), "--json"])
        check("an existing custom statusLine is refused without --chain",
              r.returncode == 2 and settings.read_bytes() == orig
              and "conflict" in r.stdout, (r.returncode, r.stdout))
        r = inst(["--install", "--chain", "--settings", str(settings), "--json"])
        chained = json.loads(settings.read_text())
        sl = chained.get("statusLine", {})
        check("--chain keeps the custom command as the base and preserves unrelated values",
              r.returncode == 0 and "--base" in sl.get("command", "")
              and "echo custom" in sl.get("command", "")
              and sl.get("stack_with_default") is True
              and chained.get("theme") == "dark", chained)
        # renderer chains base output and our bar; user edit later retained on remove.
        rendered = subprocess.run([sys.executable, "-B", str(STATUS),
                                   "--base", "echo custom"],
                                  input=json.dumps({"cwd": str(t)}), capture_output=True,
                                  text=True, timeout=10)
        check("renderer includes the chained base output", "custom" in rendered.stdout,
              rendered.stdout)
        chained["theme"] = "light"
        settings.write_text(json.dumps(chained))
        r = inst(["--remove", "--settings", str(settings), "--json"])
        restored = json.loads(settings.read_text())
        check("remove restores the chained previous custom entry and later unrelated edits",
              r.returncode == 0 and restored.get("statusLine") == {"type": "command",
                                                                  "command": "echo custom"}
              and restored.get("theme") == "light", restored)

        # later user edit to statusLine is left untouched by remove.
        fresh = t / "fresh.json"
        inst(["--install", "--settings", str(fresh), "--json"])
        d = json.loads(fresh.read_text())
        d["statusLine"] = {"type": "command", "command": "echo my-own-new-bar"}
        d["unrelated"] = True
        fresh.write_text(json.dumps(d))
        r = inst(["--remove", "--settings", str(fresh), "--json"])
        after = json.loads(fresh.read_text())
        check("remove retains a later user-edited statusLine and unrelated keys",
              r.returncode == 0 and json.loads(r.stdout).get("action") == "kept-edited"
              and after.get("statusLine", {}).get("command") == "echo my-own-new-bar"
              and after.get("unrelated") is True, (r.stdout, after))
        # a later edit to the installed command is retained on removal.
        edit = t / "edit.json"
        inst(["--install", "--settings", str(edit), "--json"])
        d = json.loads(edit.read_text())
        cmd = d["statusLine"]["command"]
        d["statusLine"]["command"] = cmd + " --max-lines 4"
        edit.write_text(json.dumps(d))
        r = inst(["--remove", "--settings", str(edit), "--json"])
        check("remove retains a later edit to our own installed command",
              r.returncode == 0 and json.loads(r.stdout).get("action") == "kept-edited"
              and "--max-lines 4" in json.loads(edit.read_text())["statusLine"]["command"],
              (r.stdout, edit.read_text()))
        # state-write failure leaves a custom chained command untouched.
        fail_state = t / "statefail"
        fail_state.mkdir()
        sf_settings = fail_state / "settings.json"
        custom_sf = {"statusLine": {"type": "command", "command": "echo user-custom"}}
        sf_settings.write_text(json.dumps(custom_sf))
        (fail_state / "planning-statusline-state.json").mkdir()
        r = inst(["--install", "--chain", "--settings", str(sf_settings), "--json"])
        check("a state-write failure preserves the custom command and settings",
              r.returncode != 0 and json.loads(sf_settings.read_text()) == custom_sf,
              (r.returncode, r.stdout, sf_settings.read_text()))
        # duplicate bar base refused.
        dup = t / "dup.json"
        dup.write_text(json.dumps({"statusLine": {
            "type": "command", "command": "python3 /x/plan-progress.py"}}))
        orig_dup = dup.read_bytes()
        r = inst(["--install", "--chain", "--settings", str(dup), "--json"])
        check("a base that already draws plan progress is refused as a duplicate bar",
              r.returncode == 2 and dup.read_bytes() == orig_dup, (r.stdout, ))
        # malformed settings unchanged; unreadable unchanged; symlink followed.
        bad = t / "bad.json"
        bad.write_text("{not json")
        r = inst(["--install", "--settings", str(bad), "--json"])
        check("malformed settings refuses and stays byte-identical",
              r.returncode == 3 and bad.read_text() == "{not json", (r.returncode, r.stdout))
        real = t / "real-settings.json"
        real.write_text(json.dumps({"keepMe": 7}))
        link = t / "link-settings.json"
        link.symlink_to(real)
        r = inst(["--install", "--settings", str(link), "--json"])
        linked = json.loads(real.read_text()) if real.exists() else {}
        check("a symlinked settings file is followed, not replaced, and unrelated keys stay",
              r.returncode == 0 and link.is_symlink()
              and linked.get("keepMe") == 7 and "statusLine" in linked, (r.stdout, r.stderr))
        broken = t / "broken-link.json"
        broken.symlink_to(t / "missing-target")
        r = inst(["--install", "--settings", str(broken), "--json"])
        check("a broken settings symlink fails safely", r.returncode != 0, r.returncode)
        if os.geteuid() != 0:
            unread = t / "unread.json"
            unread.write_text(json.dumps({"keep": 1}))
            unread.chmod(0)
            try:
                r = inst(["--install", "--settings", str(unread), "--json"])
            finally:
                unread.chmod(0o600)
            check("unreadable settings fails safely and preserves content",
                  r.returncode != 0 and json.loads(unread.read_text()) == {"keep": 1},
                  (r.returncode, r.stdout))

    # 4. Capture is bounded even when its child hangs.
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        spec = importlib.util.spec_from_file_location("antigravity_statusline", STATUS)
        sl = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sl)
        slow = t / "slow-capture.py"
        slow.write_text("import time\ntime.sleep(5)\n")
        sl.USAGE_CAPTURE = slow
        start = time.monotonic()
        sl._capture(b"{}")
        elapsed = time.monotonic() - start
        check("a hung capture child is bounded (under 2 s)", elapsed < 2.0, elapsed)
        # plan-view from a subdirectory resolves the same run and prints task/stage detail.
        sub = t / "repoplan" / "nested"
        prep, _ = make_repo(t / "repoplan")
        sub.mkdir()
        v = subprocess.run([sys.executable, "-B", str(VIEW), "--cwd", str(prep), "--json"],
                           capture_output=True, text=True, timeout=15)
        check("plan-view JSON from the repo reports the pinned group and stages",
              v.returncode == 0 and json.loads(v.stdout).get("model", {}).get("groups"),
              v.stdout[:300])
        v2 = subprocess.run([sys.executable, "-B", str(VIEW), "--cwd", str(sub)],
                            capture_output=True, text=True, timeout=15)
        check("plan-view from a subdirectory still prints the run detail",
              "task: 1.1 task1" in ANSI.sub("", v2.stdout), v2.stdout[:300])
        # FIFO state file cannot hang plan-view.
        fifo_repo = t / "fifo-repo"
        (fifo_repo / ".claude").mkdir(parents=True)
        os.mkfifo(fifo_repo / ".claude" / "plan-progress.json")
        t0 = time.monotonic()
        vf = subprocess.run([sys.executable, "-B", str(VIEW), "--cwd", str(fifo_repo)],
                            capture_output=True, text=True, timeout=8)
        check("a FIFO state file does not hang plan-view",
              vf.returncode == 0 and time.monotonic() - t0 < 5, vf.stdout[:200])
        readme_txt = (OUT / "README.md").read_text(encoding="utf-8")
        check("README names statusline.py as the statusLine command, not usage-capture --write",
              "scripts/statusline.py" in readme_txt
              and "statusLine command must run" not in readme_txt
              and "usage-capture.py --write` must run" not in readme_txt
              and "Do not configure `usage-capture.py --write`" in readme_txt)

    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
