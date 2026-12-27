#!/usr/bin/env python3
"""The built package inside the installed Pi, against a local stub model.

    python3 hosts/pi/tests/test-real-host.py

One real Pi session, in a scratch HOME and agent dir, talks to an OpenAI-compatible stub
on 127.0.0.1: no account, no network, no cost. The stub scripts the parent's tool calls and
records every request, so these are facts about the host and not about a fake Pi:
  - a dispatched child asks for the parent's model, not the profile's default one;
  - a diff over the brief limit starts no child and the parent is told why;
  - a stack skill reaches the child as a file it can read, and an uninstalled one is refused;
  - context-usage.py, run by Pi's own bash tool, measures the session (never `unknown`);
  - a new session that resumes a held run, or accepts a handoff, is linked before its first
    transition.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve()
REPO = next(d for d in HERE.parents if (d / "build" / "build.py").is_file())
OUT = REPO / "packages" / "pi"
SCRIPTS = OUT / "skills" / "executing-plans" / "scripts"
PI = shutil.which("pi")
FAILS = []
PLAN = """# Project Plan: Real host
Date: 2026-12-26

## Stage 1: Work
**Goal:** do work.
**Outcomes:** works.
**Depends on:** none
**Blocks:** none
**Risk:** LOW
**Rollback:** revert.

### Task 1.1: First
- **Status:** [ ]
- **Depends on:** none
- **Blocks:** none
- **Dispatch:** NO
- **Test:** `true`
- **Red-Green max cycles:** 3
"""


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


def text_of(message):
    c = message.get("content")
    return c if isinstance(c, str) else "\n".join(p.get("text", "") for p in c or [])


class Stub(ThreadingHTTPServer):
    """Replies to the parent from `script` in order; any other request is a child."""
    daemon_threads = True

    def __init__(self, script):
        super().__init__(("127.0.0.1", 0), Handler)
        self.script, self.parent, self.children, self.lock = script, [], [], threading.Lock()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        names = [t["function"]["name"] for t in body.get("tools", [])]
        srv = self.server
        with srv.lock:
            if "planning_dispatch" in names:
                i = len(srv.parent)
                srv.parent.append(body)
                reply = srv.script[i] if i < len(srv.script) else "done"
            else:
                srv.children.append(body)
                skill = re.search(r"## Stack skill — read (\S+) first", text_of(body["messages"][-1]))
                reply = ("read", {"path": skill.group(1)}) if skill else "child done"
        if isinstance(reply, str):
            delta, finish = {"role": "assistant", "content": reply}, "stop"
        else:
            delta, finish = {"role": "assistant", "content": None, "tool_calls": [{
                "index": 0, "id": f"call_{len(srv.parent)}_{len(srv.children)}", "type": "function",
                "function": {"name": reply[0], "arguments": json.dumps(reply[1])}}]}, "tool_calls"
        base = {"id": "x", "object": "chat.completion.chunk", "created": 1, "model": body["model"]}
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for chunk in (
                {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
                {**base, "choices": [], "usage": {"prompt_tokens": 1000, "completion_tokens": 10,
                                                  "total_tokens": 1010}}):
            self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")


def main():
    if not PI:
        print("SKIP  pi is not installed — the real-host session was NOT CHECKED")
        return 0
    with tempfile.TemporaryDirectory(prefix="pi-real-host-") as t:
        t = Path(t)
        home, repo, tmp = t / "home", t / "repo", t / "tmp"
        agent = home / ".pi" / "agent"
        agent.mkdir(parents=True)
        repo.mkdir()
        tmp.mkdir()
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("PI_") and k != "PLANNING_SUPERVISOR_ID_CMD"}
        env.update(HOME=str(home), PI_CODING_AGENT_DIR=str(agent), PI_OFFLINE="1",
                   TMPDIR=str(tmp),
                   GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
                   PYTHONDONTWRITEBYTECODE="1")
        (repo / "plan.md").write_text(PLAN)
        for args in (["init", "-q", "--template=", "-b", "run"], ["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.invalid",
                      "commit", "-q", "-m", "base"]):
            subprocess.run(["git", "-C", str(repo), *args], check=True, env=env)

        def state(op, rev, payload):
            return ("bash", {"command":
                    f"echo '{json.dumps(payload)}' | python3 -B {SCRIPTS / 'plan-state.py'} {op} "
                    f"--repo {repo} --expected-revision {rev} --operation-id {op}-{rev}"})

        def review(diff):
            return ("planning_dispatch", {"requests": [
                {"role": "code-reviewer", "task": "Review the diff.", "diff": diff}]})

        def worker(skill):
            return ("planning_dispatch", {"requests": [
                {"role": "general-worker", "task": "Edit.", "scopes": ["a"], "stack_skill": skill}]})

        usage_call = ("bash", {"command": f"python3 -B {SCRIPTS / 'context-usage.py'} --format json"})
        big = "+line of diff\n" * 9000 + "+SEEDED-DEFECT at the end\n"
        srv = Stub([
            state("init", 0, {"plan": "plan.md", "source": "test", "scope": "plan"}),
            state("transition", 1, {"phase": "task", "stage": 1, "task": "1.1",
                                    "task_desc": "First"}),
            usage_call,
            review("+small SMALL-DIFF change\n"),
            review(big),
            worker("backlog"),
            worker("no-such-skill"),
            "ACTION NEEDED: owner.",
        ])
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        models = [{"id": i, "name": i, "contextWindow": 100000, "maxTokens": 4000}
                  for i in ("default-model", "parent-model")]
        (agent / "models.json").write_text(json.dumps({"providers": {"fake": {
            "baseUrl": f"http://127.0.0.1:{srv.server_address[1]}/v1",
            "api": "openai-completions", "apiKey": "x", "models": models}}}))
        (agent / "settings.json").write_text(json.dumps(
            {"defaultProvider": "fake", "defaultModel": "default-model"}))
        try:
            r = subprocess.run([PI, "install", str(OUT)], env=env, cwd=repo, timeout=60,
                               capture_output=True, text=True, stdin=subprocess.DEVNULL)
            check("the built package installs in a scratch profile", r.returncode == 0, r.stderr)
            r = subprocess.run([PI, "--provider", "fake", "--model", "parent-model", "-p", "go"],
                               env=env, cwd=repo, timeout=90, capture_output=True, text=True,
                               stdin=subprocess.DEVNULL)
        finally:
            srv.shutdown()
            srv.server_close()
        # results[i] is what the parent saw for its i-th tool call.
        results = [text_of(b["messages"][-1]) for b in srv.parent[1:]]
        check("the scripted parent session ran to its end",
              r.returncode == 0 and len(results) == 7, (r.returncode, r.stderr[-400:], results))
        if len(results) != 7:
            return 1
        try:
            usage = json.loads(results[2])
        except ValueError:
            usage = {}
        check("context-usage.py measures the session from Pi's own bash tool",
              usage.get("verdict") == "continue" and 1010 <= usage.get("now") < 1500
              and usage.get("window") == 100000, results[2])
        models_used = [b["model"] for b in srv.children]
        check("the parent runs on the model that is not the profile default",
              {b["model"] for b in srv.parent} == {"parent-model"}, srv.parent[0]["model"])
        check("a dispatched child runs on the parent's model",
              models_used[:1] == ["parent-model"], models_used)
        check("the child received the whole small diff",
              "SMALL-DIFF" in json.dumps(srv.children[:1]), "")
        check("a refused diff or skill starts no child: one review, and one worker of two turns",
              len(srv.children) == 3, len(srv.children))
        check("a worker reads the stack skill's own file",
              "name: backlog" in text_of(srv.children[-1]["messages"][-1])
              and "completed" in results[5], (results[5][:200], len(srv.children)))
        check("a stack skill that is not installed is refused by name",
              "Dispatch blocked" in results[6] and "no-such-skill" in results[6], results[6][:300])
        check("the parent is told the diff was refused and how to split it",
              "Dispatch blocked" in results[4] and "80000" in results[4]
              and "split" in results[4], results[4][:300])

        # Each successor is a new Pi session that makes no transition. It is linked when
        # context-usage.py can measure it.
        def successor(script, **extra):
            srv = Stub([*script, usage_call, "ACTION NEEDED: owner."])
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            doc = json.loads((agent / "models.json").read_text())
            doc["providers"]["fake"]["baseUrl"] = f"http://127.0.0.1:{srv.server_address[1]}/v1"
            (agent / "models.json").write_text(json.dumps(doc))
            try:
                subprocess.run([PI, "--provider", "fake", "--model", "parent-model", "-p", "go"],
                               env={**env, **extra}, cwd=repo, timeout=90, capture_output=True,
                               text=True, stdin=subprocess.DEVNULL)
            finally:
                srv.shutdown()
                srv.server_close()
            out = [text_of(b["messages"][-1]) for b in srv.parent[1:]]
            try:
                return json.loads(out[-1]).get("verdict"), out
            except (IndexError, ValueError):
                return None, out

        hold = {"prevented_operation": "Task 1.1", "evidence": "handoff", "remaining_work": ["Task 1.1"],
                "dependency": "a new session"}
        hid = "h-a7ee187d1342b57b2eb8"
        held = subprocess.run(["bash", "-c", state("set-blocker", 2, {
            **hold, "disposition": "handoff", "handoff_id": hid,
            "reason": "context 70%"})[1]["command"]],
            env=env, capture_output=True, text=True)
        check("the run is put on hold for a handoff", held.returncode == 0, held.stdout + held.stderr)
        verdict, out = successor([])
        check("a new session that only reads the run is not linked", verdict == "unknown", out)
        verdict, out = successor([state("set-blocker", 3, {**hold, "disposition": "working"})])
        check("a new session that resumes the held run is linked", verdict == "continue", out)
        accept = ("bash", {"command": f"python3 -B {SCRIPTS / 'handoff-envelope.py'} accept --root . "
                                      f"--handoff-id {hid} --plan {repo / 'plan.md'}; echo EXIT=$?"})
        verdict, out = successor([accept], PLANNING_SUPERVISOR_ID_CMD="echo next-session")
        check("a new session that accepts the handoff is linked", verdict == "continue", out)
    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
