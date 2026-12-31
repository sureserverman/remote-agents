#!/usr/bin/env python3
"""Fixture suite for scripts/probes/claude-compact-probe.sh. No model, no login, no network.

The probe's live result is only as good as its reading of a transcript, so the reading is
tested on synthetic ones (--judge). The rest of the probe runs against a stand-in `claude` on
PATH and a throwaway HOME with a dummy login: the stand-in "installs" the build, writes a
transcript with an automatic compaction, and runs the hook and the context-usage.py the
installed build holds. What it cannot show is Claude Code itself; the probe's live run does.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PROBE = REPO / "scripts/probes/claude-compact-probe.sh"
BUILD = REPO / "plugins/claude/planning"
CARD = "PLAN RUN IN FLIGHT — read this after a compaction\nAt: Stage 1, Task 1.2 (Second)"
failures = 0

STUB = r'''#!/usr/bin/env python3
import json, os, shutil, subprocess, sys
from pathlib import Path
home, args = Path(os.environ["HOME"]), sys.argv[1:]
allowed = {"PATH", "HOME", "TERM", "CLAUDE_CODE_AUTO_COMPACT_WINDOW", "LC_CTYPE", "PWD", "SHLVL", "_", "OLDPWD"}
if set(os.environ) - allowed:
    sys.exit(f"leaked environment: {sorted(set(os.environ) - allowed)}")
login = home / ".claude/.credentials.json"
root = home / ".claude/plugins/cache/probe/planning/1"
if args[:3] == ["plugin", "marketplace", "add"]:
    (home / "market").write_text(args[3])
elif args[:2] == ["plugin", "install"]:
    assert not login.exists()
    shutil.copytree(Path((home / "market").read_text()) / "planning", root)
elif args == ["--version"]:
    print("0.0.0 (stand-in)")
else:
    assert login.stat().st_mode & 0o777 == 0o600
    resumed = "--resume" in args
    sid = args[args.index("--resume" if resumed else "--session-id") + 1]
    cwd = os.getcwd()
    slug = "".join(c if c.isalnum() else "-" for c in cwd)
    log = home / ".claude/projects" / slug / f"{sid}.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    def add(row):
        with open(log, "a") as fh:
            fh.write(json.dumps({"sessionId": sid, "cwd": cwd, "isSidechain": False, **row}) + "\n")
    if "SLEEP" in os.environ["PATH"] or "FAIL" in os.environ["PATH"]:
        add({"type": "user", "message": {"content": "."}})
        note = Path(sys.argv[0]).parent / "seen"
        note.with_suffix(".part").write_text(json.dumps({"pid": os.getpid(), "login": str(login)}))
        note.with_suffix(".part").rename(note)
        if "FAIL" in os.environ["PATH"]:
            sys.exit("API Error: the stand-in gave up")
        __import__("time").sleep(90)
    def reply(tokens):
        add({"type": "assistant", "timestamp": "2026-12-22T00:00:01Z", "message": {"role": "assistant",
             "model": "claude-haiku-5-5", "content": [{"type": "text", "text": "."}], "usage": {"input_tokens": tokens}}})
    if not resumed:
        reply(66000)
        add({"type": "system", "subtype": "compact_boundary", "timestamp": "2026-12-22T00:00:02Z",
             "compactMetadata": {"trigger": "auto", "preTokens": 67100}})
        for entry in json.load(open(root / "hooks/hooks.json"))["hooks"].get("SessionStart", []):
            if entry["matcher"] == "compact":
                payload = {"session_id": sid, "source": "compact", "cwd": cwd, "transcript_path": str(log)}
                r = subprocess.run(["bash", "-c", entry["hooks"][0]["command"]], input=json.dumps(payload),
                                   capture_output=True, text=True, env={**os.environ, "CLAUDE_PLUGIN_ROOT": str(root)})
                add({"type": "attachment", "attachment": {"type": "hook_success", "hookName": "SessionStart:compact",
                     "content": r.stdout, "stdout": r.stdout, "exitCode": r.returncode}})
        reply(30000)
    if resumed or "FORGET" not in os.environ["PATH"]:
        r = subprocess.run([sys.executable, str(root / "skills/executing-plans/scripts/context-usage.py")],
                           capture_output=True, text=True, env={**os.environ, "CLAUDE_CODE_SESSION_ID": sid})
        add({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": r.stdout + r.stderr}]}})
'''


def check(cond, msg, detail=""):
    global failures
    print(("  ok    " if cond else "  FAIL  ") + msg)
    if not cond:
        failures += 1
        print("        | " + str(detail)[:900])


def boundary(tokens, trigger="auto"):
    return {"type": "system", "subtype": "compact_boundary", "compactMetadata": {"trigger": trigger, "preTokens": tokens}}


def hook(text, name="SessionStart:compact"):
    return {"type": "attachment", "attachment": {"type": "hook_success", "hookName": name, "stdout": text, "content": ""}}


def usage(limit, source="observed"):
    line = f"context-usage: verdict=continue now=30000 window=1000000 limit={limit} limit_source={source} pct=1\n"
    return {"type": "user", "message": {"content": [{"type": "tool_result", "content": line}]}}


REPLY = {"type": "assistant", "message": {"content": []}}


def guarded(tmp):
    """An environment in which the probe can reach no login and no real `claude`."""
    home, tools = tmp / "nohome", tmp / "nobin"
    home.mkdir(exist_ok=True)
    tools.mkdir(exist_ok=True)
    (tools / "claude").write_text("#!/bin/sh\necho 'a judging case started claude' >&2\nexit 99\n")
    (tools / "claude").chmod(0o755)
    env = {**os.environ, "HOME": str(home), "PATH": f"{tools}:{os.environ['PATH']}"}
    if shutil.which("claude", path=env["PATH"]) != str(tools / "claude"):
        sys.exit("the stand-in is not the `claude` on PATH (a noexec TMPDIR?): stopping before a real one runs")
    return env


def tree(home):
    """Every path under home with its mode and content."""
    return {str(p.relative_to(home)): (p.lstat().st_mode, p.read_bytes() if p.is_file() else None) for p in home.rglob("*")}


def judge(tmp, name, rows):
    log, out = tmp / f"{name}.jsonl", tmp / f"{name}-ev"
    log.write_text("".join(json.dumps(r) + "\n" for r in rows))
    r = subprocess.run(["bash", str(PROBE), "--judge", str(log), "--evidence", str(out)],
                       capture_output=True, text=True, env=guarded(tmp))
    return r.returncode, r.stdout, r.stderr


def judging(tmp):
    good = [REPLY, boundary(67100), hook(CARD), REPLY, usage(67100)]
    rc, out, err = judge(tmp, "good", good)
    check(rc == 0 and out.splitlines() == ["compaction: auto at 67100", "card: present after the boundary",
                                           "limit: 67100 limit_source=observed"], "all three facts hold: exit 0", out + err)
    odd = {**hook(CARD), "attachment": {**hook(CARD)["attachment"], "hookName": "UserPromptSubmit"}}
    for name, rows, facts in (
        ("manual", [boundary(67100, "manual"), hook(CARD), REPLY, usage(67100)], "compaction card limit"),
        ("late", [boundary(367000), hook(CARD), REPLY, usage(367000)], "compaction"),
        ("early", [boundary(59999), hook(CARD), REPLY, usage(59999)], "compaction"),
        ("subagent", [{**boundary(67100), "isSidechain": True}, hook(CARD), REPLY, usage(67100)], "compaction card limit"),
        ("otherhook", [boundary(67100), odd, REPLY, usage(67100)], "card"),
        ("nocard", [boundary(67100), REPLY, usage(67100)], "card"),
        ("aftereply", [boundary(67100), REPLY, hook(CARD), usage(67100)], "card"),
        ("othertask", [boundary(67100), hook(CARD.replace("1.2", "1.1")), REPLY, usage(67100)], "card"),
        ("quoted", [boundary(67100), {"type": "user", "isCompactSummary": True, "message": {"content": CARD}}, REPLY, usage(67100)], "card"),
        ("second", [*good[:4], boundary(67200), REPLY, usage(67200)], "card"),
        ("default", [*good[:4], usage(67000, "env")], "limit"),
        ("computed", [*good[:4], usage(67100, "env")], "limit"),
        ("stale", [*good[:4], usage(66000)], "limit"),
        ("nocall", good[:4], "limit"),
    ):
        rc, out, err = judge(tmp, name, rows)
        failing = [line.split(":")[0] for line in out.splitlines() if "NOT SHOWN" in line]
        check(rc == 1 and failing == facts.split(), f"{name}: exit 1 on {facts.replace(' ', ', ')} alone", f"rc {rc} {out}{err}")
    ev = tmp / "blocked-ev"
    ev.mkdir()
    r = subprocess.run(["bash", "-c", 'ls() { :; }; export -f ls; mkdir "$2/rows.jsonl"; exec bash "$1" --judge "$3" --evidence "$2"',
                        "-", str(PROBE), str(ev), str(tmp / "good.jsonl")], capture_output=True, text=True, env=guarded(tmp))
    check(r.returncode == 2 and "the judge failed" in r.stderr, "a judge that cannot write its evidence exits 2, not 1", f"{r.returncode} {r.stdout}{r.stderr}")


def live(tmp, name, plugin=BUILD, expires=24, mode="", send=None, inside=False):
    """The whole probe over the stand-in; mode names what the stand-in does, by its folder."""
    base = tmp / name
    home, tools = base / "home", base / f"bin{mode}"
    scratch = home / "tmp" if inside else base / "tmp"
    for d in (home / ".claude", tools, scratch):
        d.mkdir(parents=True)
    (home / ".claude/.credentials.json").write_text(json.dumps(
        {"claudeAiOauth": {"accessToken": "dummy", "expiresAt": int((time.time() + expires * 3600) * 1000)}}))
    (tools / "claude").write_text(STUB)
    (tools / "claude").chmod(0o755)
    before = tree(home)
    env = {**os.environ, "HOME": str(home), "PATH": f"{tools}:{os.environ['PATH']}", "TMPDIR": str(scratch)}
    assert shutil.which("claude", path=env["PATH"]) == str(tools / "claude"), "the stand-in is not on PATH"
    argv = ["bash", str(PROBE), "--evidence", str(base / "ev"), "--plugin", str(plugin)]
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env) as p:
        if send:
            end = time.time() + 60
            while not (tools / "seen").exists() and time.time() < end and p.poll() is None:
                time.sleep(0.05)
            seen = json.loads((tools / "seen").read_text())
            check(Path(seen["login"]).exists() and str(scratch) in seen["login"], f"{name}: the session had its login copy in the scratch folder", seen)
            started = time.time()
            p.send_signal(send)
        out, err = p.communicate(timeout=120)
        if send:
            check(time.time() - started < 15, f"{name}: the probe ends at once", time.time() - started)
            check(not Path(f"/proc/{seen['pid']}").exists() if Path("/proc/self").exists() else True, f"{name}: the session it started is gone", seen)
    r = subprocess.CompletedProcess(argv, p.returncode, out, err)
    check(not list(scratch.iterdir()), f"{name}: the scratch folder and its login copy are gone", list(scratch.rglob("*"))[:5])
    check(tree(home) == before, f"{name}: nothing is written under the real home")
    return r, base / "ev"


def main():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        judging(tmp)
        r, ev = live(tmp, "whole")
        check(r.returncode == 0 and "limit: 67100 limit_source=observed" in r.stdout, "the built plugin: exit 0", r.stdout + r.stderr)
        kept = (ev / "rows.jsonl").read_text() if (ev / "rows.jsonl").exists() else ""
        check("Task 1.2" in kept and "dummy" not in kept, "the evidence holds the card, and no login", kept)
        bare = tmp / "bare"
        shutil.copytree(BUILD, bare)
        hooks = json.loads((bare / "hooks/hooks.json").read_text())
        del hooks["hooks"]["SessionStart"]
        (bare / "hooks/hooks.json").write_text(json.dumps(hooks))
        r, _ = live(tmp, "unregistered", plugin=bare)
        check(r.returncode == 1 and "card: NOT SHOWN" in r.stdout and r.stdout.count("NOT SHOWN") == 1,
              "without the SessionStart entry: exit 1, on the card line alone", r.stdout + r.stderr)
        r, _ = live(tmp, "forgetful", mode="FORGET")
        check(r.returncode == 0, "a session that forgot the call is asked for it once", r.stdout + r.stderr)
        r, _ = live(tmp, "expiring", expires=0.2)
        check(r.returncode == 2 and "expires" in r.stderr, "a login about to expire is refused", r.stderr)
        r, _ = live(tmp, "inside", inside=True)
        check(r.returncode == 2 and "TMPDIR" in r.stderr, "a scratch folder inside the home is refused", r.stderr)
        r, _ = live(tmp, "failing", mode="FAIL")
        check(r.returncode == 2 and "the stand-in gave up" in r.stderr, "a session that failed is a harness error, with its message", f"{r.returncode} {r.stderr}")
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            r, _ = live(tmp, sig.name, mode="SLEEP", send=sig)
            check(r.returncode == 128 + sig, f"{sig.name}: exit {128 + sig}", f"{r.returncode} {r.stderr}")
        full = tmp / "full"
        full.mkdir()
        (full / "x").write_text("")
        r = subprocess.run(["bash", str(PROBE), "--judge", str(PROBE), "--evidence", str(full)],
                           capture_output=True, text=True, env=guarded(tmp))
        check(r.returncode == 2 and "not empty" in r.stderr, "an evidence folder with files in it is refused", r.stderr)
    print("OK" if not failures else f"{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
