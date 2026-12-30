#!/usr/bin/env python3
"""Context-usage suite for the Antigravity host.

    python3 hosts/antigravity/tests/test-usage.py

Checks the built plugin's `scripts/usage-capture.py` and its context-usage.py override:
  - below, at and above both policy boundaries (handoff 80% and fit 90%; also the
    first-stage ceiling 80% and sub-plan floor 25%) agree with core verdict precedence
    and exactly match core's verdict/reason output;
  - a real status-line payload is captured atomically to the bounded private sidecar
    only when session, project, branch, run_id, revision, successful transition receipt,
    exact integer tokens/window and model all agree;
  - a rounded used_percentage alone, null/negative/non-integer tokens or window, stale
    or future timestamps, another project/branch/run/conversation, a disabled sample,
    a wrong model, an unsafe symlink/FIFO path and an oversized store never invent a
    measurement: context-usage reports unknown with null numbers;
  - stage cost, current-stage projection, --limit / limit_source, owner rollover and
    close-out precedence remain core's.
"""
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
OUT = REPO / "plugins" / "antigravity" / "planning"
CAPTURE = OUT / "scripts" / "usage-capture.py"
BIND = OUT / "scripts" / "session-bind.py"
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


def bind_session(repo, conversation="conv-1", command=None, root_conv=None,
                 expected=2, op_id="op1", cwd=None):
    if command is None:
        command = (f"python3 -B plan-state.py transition --repo {shlex.quote(str(repo))} "
                   f"--expected-revision {expected} --operation-id {op_id}")
    payload = {
        "conversationId": conversation, "rootConversationId": root_conv or conversation,
        "cwd": str(cwd or repo), "hookEventName": "PostToolUse",
        "toolCall": {"id": "t1", "name": "run_command",
                     "args": {"CommandLine": command}},
    }
    r = subprocess.run([sys.executable, "-B", str(BIND)], input=json.dumps(payload),
                       capture_output=True, text=True, timeout=30,
                       env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    return r.returncode == 0


def make_repo(root, run_id="run-1", revision=3, branch="run", bind=True):
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--template=", "-b", branch, str(root)], check=True)
    git(root, "commit", "-q", "--allow-empty", "-m", "base")
    (root / "plan.md").write_text(
        "# Project Plan: Test\n\n## Stage 1: One\n- **Scope:** `a.py`\n\n"
        "## Stage 2: Two\n- **Scope:** `a.py`\n")
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    state = {
        "schema_version": 2, "run_id": run_id, "revision": revision,
        "phase": "task", "stage": 1, "task": "1.1", "task_desc": "One",
        "plan": str(root / "plan.md"),
        "owner": {"root": str(root), "branch": branch,
                  "common": str(root / ".git"), "git_dir": str(root / ".git")},
        "receipts": {"op1": {"request": "x", "receipt": {
            "operation": "transition", "operation_id": "op1", "revision": revision,
            "run_id": run_id, "status": "ok"}}},
        "disposition": "working", "updated": stamp,
    }
    (root / ".claude").mkdir()
    (root / ".claude" / "plan-progress.json").write_text(json.dumps(state))
    if bind:
        bind_session(root)
    return state


def payload(repo, tokens=500, window=1000, conv="conv-1", model="gemini-test",
            limit=None, **extra):
    p = {
        "conversationId": conv, "rootConversationId": conv,
        "cwd": str(repo), "workspace": {"current_dir": str(repo), "repo_root": str(repo)},
        "model": {"id": model},
        "context_window": {"context_window_size": window, "context_tokens": tokens},
        "current_usage": {"context_tokens": tokens,
                          "used_percentage": (round(tokens * 100 / window)
                                              if isinstance(tokens, int) and window else None)},
    }
    if limit is not None:
        p["compaction_limit"] = limit
    p.update(extra)
    return p


def capture(repo, data, env=None):
    e = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    e.pop("ANTIGRAVITY_MODEL", None); e.pop("AGY_MODEL", None)
    e.pop("ANTIGRAVITY_CONVERSATION_ID", None); e.pop("AGY_CONVERSATION_ID", None)
    e.update(env or {})
    r = subprocess.run([sys.executable, "-B", str(CAPTURE), "--write"],
                       cwd=repo, input=json.dumps(data), capture_output=True, text=True,
                       env=e, timeout=30)
    try:
        out = json.loads(r.stdout) if r.stdout.strip() else {}
    except ValueError:
        out = {}
    return r.returncode, out, r.stderr


def read_store(repo):
    return json.loads((repo / ".claude" / "plan-context.json").read_text())


def cu(repo, *args, env=None):
    e = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    for k in ("ANTIGRAVITY_MODEL", "AGY_MODEL", "ANTIGRAVITY_CONVERSATION_ID",
              "AGY_CONVERSATION_ID", "PLANNING_SUPERVISOR_ID_CMD"):
        e.pop(k, None)
    e.update(env or {})
    r = subprocess.run([sys.executable, "-B", str(CU), "--format", "json", *args],
                       cwd=repo, capture_output=True, text=True, env=e, timeout=30)
    try:
        doc = json.loads(r.stdout) if r.stdout.strip() else {}
    except ValueError:
        doc = {}
    return r.returncode, doc, r.stderr


def main():
    check("capture adapter ships in the built plugin", CAPTURE.is_file(), str(CAPTURE))
    check("context-usage override ships in the built plugin", CU.is_file(), str(CU))
    if not CAPTURE.is_file() or not CU.is_file():
        return 1
    core = load(CORE_CU, "core_context_usage")
    fork = load(CU, "antigravity_context_usage")

    # 1. Both policy boundaries agree with core verdict precedence.
    def result(pct=10.0, proj=None, last=None, boundary=False, unknown=None,
               requested=False, closeout=False, other=None, disjoint=None):
        return {
            "now": 500, "window": 1000, "window_source": "status line, session s",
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

    # 2. Valid capture, CLI reading, limit sources and stage projection.
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        repo = t / "repo"
        state = make_repo(repo)
        rc, out, err = capture(repo, payload(repo, tokens=500, window=1000))
        check("valid top-level statusLine payload is captured", rc == 0 and out.get("written") is True,
              (out, err))
        store = read_store(repo)
        e = store["sessions"]["conv-1"]
        check("capture binds conversation, run id, revision, worktree, branch and model",
              store["schema"] == "antigravity-plan-context.v1"
              and e["conversation_id"] == "conv-1" and e["root_conversation_id"] == "conv-1"
              and e["run_id"] == state["run_id"] and e["revision"] == state["revision"]
              and Path(e["project_root"]).resolve() == repo.resolve()
              and e["branch"] == "run" and e["model"] == "gemini-test"
              and e["tokens"] == 500 and e["window"] == 1000, e)
        # The real statusLine shape: current_usage carries input plus cache tokens,
        # context_window.context_window_size is raw capacity, and the rounded
        # used_percentage is never converted to tokens.
        real = payload(repo, tokens=500, window=1000)
        real["current_usage"] = {"input_tokens": 100, "cache_read_input_tokens": 250,
                                 "cache_creation_input_tokens": 150,
                                 "used_percentage": 50}
        real["context_window"] = {"context_window_size": 1000,
                                  "total_input_tokens": 99999,
                                  "used_percentage": 50}
        rc, out, _ = capture(repo, real)
        e_real = read_store(repo)["sessions"]["conv-1"]
        check("real input+cache token fields are summed exactly and cumulative totals ignored",
              out.get("written") is True and e_real["tokens"] == 500
              and e_real["window"] == 1000, (out, e_real))
        mode = stat.S_IMODE((repo / ".claude" / "plan-context.json").stat().st_mode)
        check("sidecar is private (0600)", mode == 0o600, oct(mode))
        rc, doc, err = cu(repo)
        check("reader reports exact sample and first-stage continue",
              rc == 0 and doc.get("verdict") == "continue" and doc.get("now") == 500
              and doc.get("window") == 1000 and doc.get("limit") == 1000
              and doc.get("limit_source") == "window" and doc.get("pct") == 50.0
              and doc.get("session") == "conv-1", (doc, err))
        # --limit wins as flag
        rc, doc, _ = cu(repo, "--limit", "500")
        check("--limit wins with limit_source flag and affects the verdict",
              doc.get("limit") == 500 and doc.get("limit_source") == "flag"
              and doc.get("pct") == 100.0 and doc.get("verdict") == "handoff", doc)
        # --window wins over sample window
        rc, doc, _ = cu(repo, "--window", "2000")
        check("--window sets window_source and percentages",
              doc.get("window") == 2000 and doc.get("window_source") == "--window"
              and doc.get("pct") == 25.0, doc)
        # exact sample limit -> limit_source sample
        rc, out, _ = capture(repo, payload(repo, tokens=600, window=1000, limit=800))
        rc, doc, _ = cu(repo)
        check("an exact sample limit is used with limit_source sample",
              doc.get("limit") == 800 and doc.get("limit_source") == "sample"
              and doc.get("pct") == 75.0, doc)
        # Stage green commit and later reading: last stage cost and projected pct.
        git(repo, "commit", "-q", "--allow-empty", "-m", "Stage 1 green")
        rc, out, _ = capture(repo, payload(repo, tokens=700, window=1000))
        rc, doc, _ = cu(repo)
        check("current-stage cost and projected pct come from the green boundary",
              doc.get("now") == 700 and doc.get("last_stage_cost") == 200
              and doc.get("projected_pct") == 90.0 and doc.get("verdict") == "continue", doc)
        rc, out, _ = capture(repo, payload(repo, tokens=810, window=1000))
        rc, doc, _ = cu(repo)
        check("above the handoff boundary after a projected stage hands off",
              doc.get("pct") == 81.0 and doc.get("verdict") == "handoff", doc)

        # 3. Null / rounded-only / malformed inputs never write or invent numbers.
        for label, bad in [
            ("rounded used_percentage only", {"conversationId": "c", "rootConversationId": "c",
             "cwd": str(repo), "workspace": {"repo_root": str(repo)}, "model": "m",
             "current_usage": {"used_percentage": 80}}),
            ("null tokens", payload(repo, tokens=None)),
            ("negative tokens", payload(repo, tokens=-5)),
            ("float tokens", payload(repo, tokens=1.5)),
            ("zero window", payload(repo, window=0)),
            ("missing model", {k: v for k, v in payload(repo).items() if k != "model"}),
            ("subagent conversation", payload(repo, rootConversationId="parent-7")),
            ("disabled payload", payload(repo, disabled=True)),
        ]:
            rc, out, _ = capture(repo, bad)
            check(f"capture refuses {label}", rc == 0 and out.get("written") is not True, out)
        # Null store values are ignored on read.
        store = read_store(repo)
        store["sessions"]["conv-1"]["tokens"] = None
        (repo / ".claude" / "plan-context.json").write_text(json.dumps(store))
        rc, doc, _ = cu(repo)
        check("null tokens in the store return unknown with null numbers",
              doc.get("verdict") == "unknown" and doc.get("now") is None
              and doc.get("pct") is None, doc)

        # 4. Stale, foreign, disabled and wrong-model inputs never invent a measurement.
        rc, out, _ = capture(repo, payload(repo, tokens=700, window=1000))
        check("recapture restores a fresh sample", out.get("written") is True, out)
        rc, good, _ = cu(repo)
        check("fresh matching sample is readable", good.get("now") == 700, good)
        orig = read_store(repo)

        def write(s):
            (repo / ".claude" / "plan-context.json").write_text(json.dumps(s))

        def session(s):
            return s["sessions"]["conv-1"]

        import copy
        s = copy.deepcopy(orig)
        old = (datetime.datetime.now(datetime.timezone.utc)
               - datetime.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        session(s)["updated"] = old
        write(s)
        rc, doc, _ = cu(repo)
        check("stale sample is unknown and invents no numbers",
              doc.get("verdict") == "unknown" and doc.get("now") is None
              and "min old" in doc.get("reason", ""), doc)

        s = copy.deepcopy(orig); session(s)["run_id"] = "other-run"; write(s)
        rc, doc, _ = cu(repo)
        check("foreign run id is unknown", doc.get("verdict") == "unknown" and doc.get("now") is None, doc)

        s = copy.deepcopy(orig); session(s)["project_root"] = str(t / "other"); write(s)
        rc, doc, _ = cu(repo)
        check("foreign project root is unknown", doc.get("verdict") == "unknown" and doc.get("now") is None, doc)

        s = copy.deepcopy(orig); s["project_root"] = str(t / "other"); write(s)
        rc, doc, _ = cu(repo)
        check("foreign store project is unknown", doc.get("verdict") == "unknown", doc)

        s = copy.deepcopy(orig); session(s)["branch"] = "other-branch"; write(s)
        rc, doc, _ = cu(repo)
        check("foreign branch is unknown", doc.get("verdict") == "unknown", doc)

        s = copy.deepcopy(orig); session(s)["revision"] = 99; write(s)
        rc, doc, _ = cu(repo)
        check("stale revision is unknown", doc.get("verdict") == "unknown", doc)

        s = copy.deepcopy(orig); session(s)["enabled"] = False; write(s)
        rc, doc, _ = cu(repo)
        check("disabled session is unknown",
              doc.get("verdict") == "unknown" and "disabled" in doc.get("reason", ""), doc)

        s = copy.deepcopy(orig); s["disabled"] = True; write(s)
        rc, doc, _ = cu(repo)
        check("disabled store is unknown",
              doc.get("verdict") == "unknown" and "disabled" in doc.get("reason", ""), doc)

        write(copy.deepcopy(orig))
        rc, doc, _ = cu(repo, "--model", "other-model")
        check("wrong --model is unknown", doc.get("verdict") == "unknown"
              and "model" in doc.get("reason", ""), doc)
        rc, doc, _ = cu(repo, env={"AGY_MODEL": "other-model"})
        check("wrong AGY_MODEL is unknown", doc.get("verdict") == "unknown"
              and "model" in doc.get("reason", ""), doc)
        rc, doc, _ = cu(repo, "--model", "gemini-test")
        check("matching --model is accepted", doc.get("verdict") != "unknown", doc)
        rc, doc, _ = cu(repo, env={"ANTIGRAVITY_CONVERSATION_ID": "other-conv"})
        check("a foreign driving conversation is unknown",
              doc.get("verdict") == "unknown" and "conversation" in doc.get("reason", ""), doc)

        # 5. Unsafe paths and size: symlink, FIFO, oversized store.
        outside = t / "outside.json"
        outside.write_text(json.dumps(orig))
        sidecar = repo / ".claude" / "plan-context.json"
        sidecar.unlink()
        sidecar.symlink_to(outside)
        rc, doc, _ = cu(repo)
        check("a symlinked sidecar is refused as unknown", doc.get("verdict") == "unknown", doc)
        capture(repo, payload(repo, tokens=650))
        check("capture replaces a symlinked sidecar without writing through it",
              sidecar.is_file() and not sidecar.is_symlink()
              and json.loads(outside.read_text()) == orig
              and read_store(repo)["sessions"]["conv-1"]["tokens"] == 650)
        sidecar.unlink()
        os.mkfifo(sidecar)
        rc, doc, _ = cu(repo)
        check("a FIFO sidecar is refused without blocking", doc.get("verdict") == "unknown", doc)
        sidecar.unlink()
        sidecar.write_bytes(b"{" + b" " * (64 * 1024 + 10) + b"}")
        rc, doc, _ = cu(repo)
        check("an oversized sidecar is unknown", doc.get("verdict") == "unknown", doc)
        sidecar.unlink()
        sidecar.write_text(json.dumps(orig))
        # a symlinked .claude directory is refused
        repo2 = t / "repo2"
        state2 = make_repo(repo2)
        real_claude = repo2 / ".claude"
        moved = t / "real-claude"
        real_claude.rename(moved)
        real_claude.symlink_to(moved)
        rc, out, _ = capture(repo2, payload(repo2, tokens=500, window=1000))
        check("capture refuses a symlinked .claude directory", out.get("written") is not True, out)
        rc, doc, _ = cu(repo2)
        check("reader refuses a symlinked .claude directory", doc.get("verdict") == "unknown", doc)

    # 6. Session-to-run binding: capture alone is not enough; only a real successful
    # transition observed in the session binds it, and a successor supersedes the old one.
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        r = t / "unbound"
        make_repo(r, bind=False)
        bind_file = r / ".claude" / "plan-session-bindings.json"
        rc, out, _ = capture(r, payload(r, tokens=500, window=1000))
        check("capture stores a sample even before a transition was observed",
              out.get("written") is True, out)
        rc, doc, _ = cu(r)
        check("a sample from a conversation with no observed state transition is unknown",
              doc.get("verdict") == "unknown" and doc.get("now") is None, doc)
        repo_cmd = f"--repo {shlex.quote(str(r))}"
        neg = [
            ("subagent", dict(root_conv="parent-9")),
            ("grep mention", dict(command="grep plan-state.py transition docs/plan.md")),
            ("echo mention with python token",
             dict(command=f"echo python3 plan-state.py transition {repo_cmd} "
                          "--expected-revision 2 --operation-id op1")),
            ("grep mention with python token",
             dict(command=f"grep python3 plan-state.py transition {repo_cmd} "
                          "--expected-revision 2 --operation-id op1 file")),
            ("heredoc body text",
             dict(command=f"cat <<'EOF'\npython3 plan-state.py transition {repo_cmd} "
                          "--expected-revision 2 --operation-id op1\nEOF")),
            ("invalid extra argument",
             dict(command=f"python3 plan-state.py transition {repo_cmd} "
                          "--expected-revision 2 --operation-id op1 --bogus 1")),
            ("python - non-script stdin",
             dict(command=f"python3 - plan-state.py transition {repo_cmd} "
                          "--expected-revision 2 --operation-id op1")),
            ("python --version then script text",
             dict(command=f"python3 --version plan-state.py transition {repo_cmd} "
                          "--expected-revision 2 --operation-id op1")),
            ("python -V then script text",
             dict(command=f"python3 -V plan-state.py transition {repo_cmd} "
                          "--expected-revision 2 --operation-id op1")),
            ("python -h then script text",
             dict(command=f"python3 -h plan-state.py transition {repo_cmd} "
                          "--expected-revision 2 --operation-id op1")),
            ("python -c then script text",
             dict(command=f"python3 -c pass plan-state.py transition {repo_cmd} "
                          "--expected-revision 2 --operation-id op1")),
            ("python -m module then script text",
             dict(command=f"python3 -m json plan-state.py transition {repo_cmd} "
                          "--expected-revision 2 --operation-id op1")),
            ("backslash-newline echo mention",
             dict(command=f"echo \\\npython3 -B plan-state.py transition {repo_cmd} "
                          "--expected-revision 2 --operation-id op1")),
            ("non-transition command", dict(command="python3 plan-state.py show")),
            ("stale expected revision", dict(expected=3)),
            ("unknown operation id", dict(op_id="missing")),
        ]
        for label, kwargs in neg:
            bind_session(r, **kwargs)
            check(f"a {label} never binds", not bind_file.exists(), bind_file)
            rc, doc, _ = cu(r)
            check(f"after {label} the sample stays unknown",
                  doc.get("verdict") == "unknown" and doc.get("now") is None, doc)
        # A state larger than the 64 KiB sidecar limit must still be readable for binding.
        big = t / "big-state"
        make_repo(big, bind=False)
        big_file = big / ".claude" / "plan-progress.json"
        big_doc = json.loads(big_file.read_text())
        big_doc["padding"] = "x" * 70000
        big_file.write_text(json.dumps(big_doc))
        bind_session(big, cwd=t)
        check("a >64 KiB state binds (explicit --repo parsed from the command, not cwd)",
              (big / ".claude" / "plan-session-bindings.json").is_file())
        # A heredoc that feeds stdin to the real transition command still binds.
        h = t / "valid-heredoc"
        make_repo(h, bind=False)
        hcmd = (f"python3 plan-state.py transition --repo {shlex.quote(str(h))} "
                "--expected-revision 2 --operation-id op1 <<'EOF'\n"
                '{"phase": "task"}\nEOF')
        bind_session(h, command=hcmd)
        check("a real transition with a stdin heredoc binds",
              (h / ".claude" / "plan-session-bindings.json").is_file())
        # Commands as models write them, counted in real session histories on 2026-12-26.
        tr = "python3 /x/skills/executing-plans/scripts/plan-state.py transition"
        real = [
            ("quoted $PWD", '--repo "$PWD" --expected-revision 2 --operation-id op1', True),
            ("$(pwd)", "--repo $(pwd) --expected-revision 2 --operation-id op1", True),
            ("output to /dev/null",
             "--repo . --expected-revision 2 --operation-id op1 >/dev/null && echo ok", True),
            ("stderr joined and piped",
             "--repo . --expected-revision 2 --operation-id op1 2>&1 | tail -1", True),
            ("a revision right before a redirect",
             "--repo . --operation-id op1 --expected-revision 2 > /dev/null", True),
            ("a here-string", """--repo . --expected-revision 2 --operation-id op1 <<< '{}'""",
             True),
            ("a time-stamped id",
             '--repo "$PWD" --expected-revision 2 --operation-id op$(date +%s) 2>&1', True),
            ("a quoted time-stamped id",
             '--repo . --expected-revision 2 --operation-id "op$(date +%s)"', True),
            ("a revision held in a variable",
             '--repo . --expected-revision "$rev" --operation-id op1', True),
            ("python -m after it",
             "--repo . --expected-revision 2 --operation-id op1 && python3 -m unittest -v", True),
            ("an id whose fixed part differs",
             "--repo . --expected-revision 2 --operation-id gate$(date +%s)", False),
            ("an id with no fixed part",
             '--repo . --expected-revision 2 --operation-id "$ID"', False),
            ("a stale revision beside a variable id",
             "--repo . --expected-revision 1 --operation-id op$(date +%s)", False),
            ("a literal repo that is not there",
             "--repo /no/such/dir --expected-revision 2 --operation-id op1", False),
        ]
        for i, (label, tail, want) in enumerate(real):
            rr = t / f"real-{i}"
            make_repo(rr, bind=False)
            bind_session(rr, command=f"echo '{{}}' | {tr} {tail}")
            got = (rr / ".claude" / "plan-session-bindings.json").exists()
            check(f"real shape: {label} {'binds' if want else 'never binds'}", got is want, got)
        # A session that adopts a handoff takes the run off hold before its first transition.
        # The hook sees no output, so the command and the saved receipt have to agree. The
        # commands are real successors' (paths and texts replaced).
        ps = "python3 /x/skills/executing-plans/scripts/plan-state.py"
        flags = "--expected-revision 2 --operation-id s3-resume"
        accept = "python3 $S/handoff-envelope.py accept --root $R --handoff-id $ID --plan $P"
        resumes = [
            ("a resume", f'{ps} set-blocker --repo "$R" {flags}; echo "exit $?"', "working", True),
            ("a resume into repair", f"{ps} set-blocker --repo . {flags}", "repairing", True),
            ("a resume with its flags first", f"{ps} --repo . {flags} set-blocker", "working", True),
            ("a resume and the accept after it",
             f'{ps} set-blocker --repo $R {flags}; e=$?; echo "exit $e"\n'
             f'[ $e = 0 ] && {{ {accept}; echo "accept $?"; }}', "working", True),
            ("a resume under timeout", f"timeout -k 2 30 {ps} set-blocker --repo $R {flags}",
             "working", True),
            ("a hold for a handoff", f"{ps} set-blocker --repo . {flags}", "handoff", False),
            ("a hold for the owner", f"{ps} set-blocker --repo . {flags}",
             "awaiting_owner_decision", False),
            ("a resume the state has moved past",
             f"{ps} set-blocker --repo . --expected-revision 1 --operation-id s3-resume",
             "working", False),
            ("a refused resume, whose id has no receipt",
             f"{ps} set-blocker --repo . --expected-revision 2 --operation-id other", "working", False),
            ("a transition command naming a resume's id", f"{ps} transition --repo . {flags}",
             "working", False),
            ("an accept alone", accept, "working", False),
            ("a mention of a resume", f"echo {ps} set-blocker --repo . {flags}", "working", False),
        ]
        for i, (label, command, disposition, want) in enumerate(resumes):
            rr = t / f"resume-{i}"
            state = make_repo(rr)  # the predecessor, conv-1, is linked
            state.update(disposition=disposition, receipts={"s3-resume": {"request": "x", "receipt": {
                "operation": "set-blocker", "operation_id": "s3-resume", "revision": 3,
                "run_id": "run-1", "status": "ok", "disposition": disposition, "blocker": None}}})
            (rr / ".claude" / "plan-progress.json").write_text(json.dumps(state))
            bind_session(rr, conversation="successor", command=f"echo '{{}}' | {command}")
            linked = list(json.loads((rr / ".claude" / "plan-session-bindings.json")
                                     .read_text())["bindings"])
            check(f"{label} {'links the successor alone' if want else 'never links'}",
                  linked == (["successor"] if want else ["conv-1"]), linked)
        check("session bindings need the state-bound transition hook", bind_session(r))
        check("the observed transition writes the binding file", bind_file.is_file())
        rc, doc, _ = cu(r)
        check("after the hook observes a successful transition, the same sample is read",
              doc.get("verdict") != "unknown" and doc.get("now") == 500, doc)
        # A successor session's own transition supersedes the predecessor's binding
        # (same-root handoff); it is not ambiguous forever.
        check("a successor conversation can bind on its own transition",
              bind_session(r, conversation="conv-2"))
        rc, doc, _ = cu(r)
        check("the predecessor binding is superseded and its sample is refused",
              doc.get("verdict") == "unknown" and doc.get("now") is None, doc)
        capture(r, payload(r, conv="conv-2", tokens=500, window=1000))
        rc, doc, _ = cu(r)
        check("the successor session's sample is read after handoff",
              doc.get("verdict") != "unknown" and doc.get("now") == 500
              and doc.get("session") == "conv-2", doc)
        # A binding file holding two conversations for the same run is ambiguous and
        # every sample is refused.
        doc_b = json.loads(bind_file.read_text())
        doc_b["bindings"]["conv-3"] = dict(doc_b["bindings"]["conv-2"],
                                           conversation_id="conv-3",
                                           root_conversation_id="conv-3")
        bind_file.write_text(json.dumps(doc_b))
        rc, doc, _ = cu(r)
        check("two conversations present in the binding file are ambiguous",
              doc.get("verdict") == "unknown" and doc.get("now") is None, doc)
        # Unbound foreign conversation with its own captured sample.
        r2 = t / "foreign-conv"
        make_repo(r2, bind=False)
        capture(r2, payload(r2, conversation="conv-other", tokens=500, window=1000))
        rc, doc, _ = cu(r2)
        check("a foreign conversation's sample without its own transition is unknown",
              doc.get("verdict") == "unknown", doc)

    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
