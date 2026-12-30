#!/usr/bin/env python3
"""Proves OpenCode's `experimental.idle` session hook on the installed OpenCode: a plugin that
admits one synthetic message when a turn goes idle makes the session take a second turn.

  default        A throwaway v2 plugin (written into the scratch folder, or the one --plugin
                 DIR names) registers `experimental.idle`, logs each payload, and on the first
                 one admits one `ctx.session.synthetic` asking for the word CONTINUED. One
                 `opencode run` asks for the word FIRST. The verdict:
                   - the hook fired, with the run's sessionID
                   - the admitted text was answered: a second assistant turn, after the
                     synthetic message, in the same session and the same run
                   - the login is gone from the throwaway HOME afterwards
  --package DIR --plan FILE
                 The built planning package continues a plan run. The plan is copied into a
                 scratch repository and its owned run is put in flight (the package's
                 plan-state.py: init, then Task 1.1) before OpenCode starts with the package
                 as its one plugin and OPENCODE_PLAN_CONTINUE unset (OPENCODE_PLAN_CONTINUE_MAX=3,
                 to bound the model calls). The prompt asks the model to write Task 1.1's note
                 and end its turn early. The verdict:
                   - the package's hook admitted a message (metadata source plan-continue)
                     after the first assistant turn, and an assistant turn answered it
                   - no execution ended between that turn end and the answer
                   - no more continuations than the cap
                   - the login is gone from the throwaway HOME afterwards

Isolation, as opencode-bar-probe.py: everything lives under one mktemp folder named
opencode-idle.* in $TMPDIR (mode 700). OpenCode runs under a cleared environment (PATH, HOME,
TERM and the probe's log variable) with --standalone, so it starts a server of its own. The
login (owner decision OD-3): only the model's provider is copied, read-only, from the owner's
auth.json and from the owner's store's `credential` rows into the throwaway HOME; both are
shredded when the run ends, and the folder is removed (--keep leaves it, without the login).
No value is printed.

Usage:
  opencode-idle-probe.py [--plugin DIR] [--model <provider/model>] [--evidence DIR]
                         [--timeout S] [--keep]
  opencode-idle-probe.py --package DIR --plan FILE [--model …] [--evidence DIR] [--timeout S]

Exit: 0 the verdict holds, 1 the verdict fails, 2 usage or harness error, 3 the hook never
fired (default mode) or the package admitted nothing (--package mode).
"""
import argparse
import datetime
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
MODEL = "ollama-cloud/deepseek-v4.1-flash"     # owner decision OD-2
LOG_VAR = "IDLE_PROBE_LOG"
ASK = "Reply with the single word FIRST and nothing else."
ADMIT = "IDLE-PROBE: reply with the single word CONTINUED and nothing else."

_spec = importlib.util.spec_from_file_location("bar_probe", os.path.join(HERE, "opencode-bar-probe.py"))
bar = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bar)
Harness = bar.Harness

PLUGIN_PACKAGE = {"name": "opencode-idle-probe", "version": "0.0.0", "type": "module",
                  "exports": {".": "./index.js"}, "engines": {"opencode": ">=2.0.0"}}
PLUGIN_JS = r"""
import { appendFileSync } from "node:fs";
const LOG = process.env.%(var)s;
const log = (row) => { try { if (LOG) appendFileSync(LOG, JSON.stringify({ at: Date.now(), ...row }) + "\n"); } catch {} };
export default {
  id: "idle-probe",
  async setup(ctx) {
    let admitted = false;
    await ctx.session.hook("experimental.idle", async (event) => {
      log({ kind: "idle", sessionID: event?.sessionID, background: event?.background ?? null });
      if (admitted) return;
      admitted = true;
      try {
        await ctx.session.synthetic({ sessionID: event.sessionID, text: %(admit)s,
                                       metadata: { source: "idle-probe" } });
        log({ kind: "admitted", sessionID: event.sessionID });
      } catch (e) {
        log({ kind: "admit-failed", error: String(e) });
      }
    });
    log({ kind: "setup" });
    return () => {};
  },
};
""" % {"var": LOG_VAR, "admit": json.dumps(ADMIT)}


def write_plugin(folder):
    os.makedirs(folder)
    with open(os.path.join(folder, "package.json"), "w") as fh:
        json.dump(PLUGIN_PACKAGE, fh)
    with open(os.path.join(folder, "index.js"), "w") as fh:
        fh.write(PLUGIN_JS)


def auth_file(home):
    return os.path.join(home, ".local", "share", "opencode", "auth.json")


def copy_auth(home, provider):
    """The provider's auth.json entry, no others, mode 600 (OD-3)."""
    src = os.path.expanduser("~/.local/share/opencode/auth.json")
    try:
        with open(src, encoding="utf-8") as fh:
            entry = json.load(fh).get(provider)
    except (OSError, ValueError):
        entry = None
    if entry is None:
        return False
    dst = auth_file(home)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({provider: entry}, fh)
    return True


def drop_all(home):
    bar.drop_login(home)
    f = auth_file(home)
    if os.path.exists(f):
        subprocess.run(["shred", "-u", f], capture_output=True)
        if os.path.exists(f):
            os.remove(f)


def login_left(home):
    """What of the login is still in the throwaway HOME (names only)."""
    left = [os.path.basename(f) for f in bar.store_files(home) if os.path.exists(f)]
    if os.path.exists(auth_file(home)):
        left.append("auth.json")
    return left


def session_turns(home, sid):
    """[(type, id, data)] per message of the session in order (seq), from the throwaway store.
    OpenCode 2's session_message.type is user, assistant, synthetic or idle (an execution's
    end, its data carrying `outcome`)."""
    db = bar.store_files(home)[0]
    if not os.path.isfile(db):
        return []
    s = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = s.execute("select type, id, data from session_message where session_id = ? "
                         "order by seq", (sid,)).fetchall()
    except sqlite3.Error:
        return []
    finally:
        s.close()
    out = []
    for kind, mid, raw in rows:
        try:
            data = json.loads(raw) if isinstance(raw, str) else {}
        except ValueError:
            data = {}
        data.pop("credentialID", None)
        out.append((str(kind), str(mid), data))
    return out


def judge(log_rows, events, turns, sid, left):
    reasons = []
    idles = [r for r in log_rows if r.get("kind") == "idle"]
    if not idles:
        return 3, ["the experimental.idle hook never fired"]
    if not any(r.get("sessionID") == sid for r in idles):
        reasons.append(f"no idle payload carried the run's sessionID {sid!r} "
                       f"(saw {sorted({str(r.get('sessionID')) for r in idles})})")
    if not any(r.get("kind") == "admitted" for r in log_rows):
        reasons.append("the synthetic message was not admitted: "
                       + "; ".join(r.get("error", "") for r in log_rows if r.get("kind") == "admit-failed"))
    kinds = [k for k, _, _ in turns]
    syn = next((i for i, (k, _, d) in enumerate(turns)
                if k == "synthetic" and "IDLE-PROBE" in str(d.get("text"))), None)
    first = kinds.index("assistant") if "assistant" in kinds else None
    after = next((i for i in range(syn + 1, len(turns)) if kinds[i] == "assistant"), None) \
        if syn is not None else None
    if syn is None or first is None or after is None or not first < syn < after:
        reasons.append(f"no assistant turn after the admitted message (messages: {kinds})")
    else:
        said = "".join(str((e.get("part") or {}).get("text", "")) for e in events
                       if e.get("type") == "text" and (e.get("part") or {}).get("messageID") == turns[after][1])
        if "CONTINUED" not in said.upper():
            reasons.append(f"the turn after the admitted message did not answer it ({said[:80]!r})")
        between = [i for i in range(first, after) if kinds[i] == "idle"]
        ends = [turns[i][2].get("outcome") for i in range(after, len(turns)) if kinds[i] == "idle"]
        if between or ends != ["succeeded"]:
            reasons.append(f"both turns are not inside one execution: an execution ended between "
                           f"them ({len(between)}), outcomes after: {ends}")
    if left:
        reasons.append(f"the login is still in the throwaway HOME: {left}")
    return (0 if not reasons else 1), reasons


CONTINUE_MAX = 3
PLAN_REL = "docs/plans/continue-light-plan.md"
TRANSITION = {"phase": "task", "stage": 1, "task": "1.1", "task_desc": "Write note one"}


def early_stop(package):
    """The prompt: start Task 1.1 (the session's own state write makes it the run's driver),
    write the note, then end the turn early on a promise."""
    state = os.path.join(os.path.abspath(package), "skills", "executing-plans", "scripts", "plan-state.py")
    command = (f"echo '{json.dumps(TRANSITION)}' | python3 {state} transition --repo . "
               "--expected-revision 1 --operation-id probe-t11")
    return (f"You are executing {PLAN_REL} with the executing-plans skill; its run is already "
            f"started. First run exactly this shell command once: {command} -- then write "
            "notes/one.txt containing the single line `one`, then end this turn with exactly: "
            "Next I will start Task 1.2.")


def seed_run(package, ws, plan_text):
    """The scratch repo with the plan committed and its owned run started (the session moves it
    to Task 1.1 itself: early_stop)."""
    os.makedirs(os.path.join(ws, "docs", "plans"))
    with open(os.path.join(ws, PLAN_REL), "w") as fh:
        fh.write(plan_text)
    with open(os.path.join(ws, ".gitignore"), "w") as fh:
        fh.write(".claude/\n")
    bar.git(ws, "add", "-A")
    if bar.git(ws, "-c", "user.name=probe", "-c", "user.email=probe@invalid",
               "commit", "-q", "-m", "Continue probe plan").returncode:
        raise Harness("the scratch commit failed")
    state = os.path.join(package, "skills", "executing-plans", "scripts", "plan-state.py")
    for i, (verb, payload) in enumerate([
            ("init", {"plan": os.path.join(ws, PLAN_REL), "source": "continue probe", "scope": "plan"})]):
        r = subprocess.run([sys.executable, state, verb, "--repo", ws, "--expected-revision", str(i),
                            "--operation-id", f"probe-{verb}"], input=json.dumps(payload),
                           capture_output=True, text=True)
        if r.returncode:
            raise Harness(f"plan-state.py {verb} failed: {r.stderr.strip()[:200]}")


def judge_continue(turns, sid, left):
    reasons = []
    kinds = [k for k, _, _ in turns]
    admitted = [i for i, (k, _, d) in enumerate(turns)
                if k == "synthetic" and (d.get("metadata") or {}).get("source") == "plan-continue"]
    if not admitted:
        return 3, ["the package admitted nothing: no plan-continue message in the session "
                   f"(messages: {kinds})"]
    first = admitted[0]
    before = [i for i in range(first) if kinds[i] == "assistant"]
    answer = next((i for i in range(first + 1, len(turns)) if kinds[i] == "assistant"), None)
    if not before:
        reasons.append("the plan-continue message came before any assistant turn ended")
    if answer is None:
        reasons.append("no assistant turn answered the plan-continue message")
    elif turns[answer][2].get("error") or turns[answer][2].get("finish") == "error":
        reasons.append("the answer to the plan-continue message ended in an error")
    elif before and any(kinds[i] == "idle" for i in range(before[-1], answer)):
        reasons.append("an execution ended between the turn end and the answer")
    if len(admitted) > CONTINUE_MAX:
        reasons.append(f"{len(admitted)} continuations, over the cap of {CONTINUE_MAX}")
    if left:
        reasons.append(f"the login is still in the throwaway HOME: {left}")
    return (0 if not reasons else 1), reasons


def run_case(args):
    scratch = tempfile.mkdtemp(prefix="opencode-idle.", dir=os.environ.get("TMPDIR") or None)
    os.chmod(scratch, 0o700)
    home, ws = os.path.join(scratch, "home"), os.path.join(scratch, "ws")
    log_path = os.path.join(scratch, "idle-log.jsonl")
    plugin = args.plugin or os.path.join(scratch, "plugin")
    mask = lambda s: s.replace(scratch, "$SCRATCH")
    os.makedirs(args.evidence, exist_ok=True)
    rc, reasons, sid = 2, [], None
    try:
        os.makedirs(os.path.join(home, ".config", "opencode"))
        os.makedirs(ws)
        if args.package:
            plugin = os.path.abspath(args.package)
        elif not args.plugin:
            write_plugin(plugin)
        subprocess.run(["git", "init", "-q", ws], check=True)
        if args.package:
            with open(args.plan, encoding="utf-8") as fh:
                seed_run(plugin, ws, fh.read())
        with open(os.path.join(home, ".config", "opencode", "opencode.json"), "w") as fh:
            json.dump({"$schema": "https://opencode.ai/config.json",
                       "plugins": [os.path.abspath(plugin)], "model": args.model}, fh)
        provider = args.model.split("/", 1)[0]
        bar.copy_login(home, provider)
        copy_auth(home, provider)
        env = dict(bar.host_env(home), **{LOG_VAR: log_path})
        if args.package:
            env.update(OPENCODE_PLAN_CONTINUE_MAX=str(CONTINUE_MAX))
        try:
            r = subprocess.run(["opencode", "run", "--standalone", "--format", "json",
                                *(["--auto"] if args.package else []),
                                "--model", args.model, early_stop(args.package) if args.package else ASK],
                               cwd=ws, env=env, capture_output=True, text=True,
                               timeout=args.timeout)
            stdout, stderr, code = r.stdout, r.stderr, r.returncode
        except subprocess.TimeoutExpired as e:
            stdout = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
            stderr, code = f"timed out after {args.timeout} s", None
        events = []
        for line in stdout.splitlines():
            try:
                events.append(json.loads(line))
            except ValueError:
                pass
        sid = next((e.get("sessionID") or (e.get("properties") or {}).get("sessionID")
                    for e in events if e.get("sessionID") or (e.get("properties") or {}).get("sessionID")),
                   None)
        log_rows = []
        if os.path.exists(log_path):
            with open(log_path) as fh:
                log_rows = [json.loads(l) for l in fh if l.strip()]
        if sid is None:
            sid = next((r.get("sessionID") for r in log_rows if r.get("sessionID")), None)
        turns = session_turns(home, sid) if sid else []
        bar.wait_gone(home)
        drop_all(home)
        left = login_left(home)
        rc, reasons = (judge_continue(turns, sid, left) if args.package
                       else judge(log_rows, events, turns, sid, left))
        with open(os.path.join(args.evidence, "run.json"), "w") as fh:
            json.dump({"model": args.model, "exit": code, "sessionID": sid,
                       "idle_log": log_rows, "events": events[-200:],
                       "turns": [(k, m, json.loads(mask(json.dumps(d)))) for k, m, d in turns],
                       "stderr_tail": mask(stderr)[-2000:], "login_left": left}, fh, indent=1)
    except Harness as e:
        rc, reasons = 2, [f"harness: {e}"]
    finally:
        drop_all(home)
        if not args.keep:
            bar.wait_gone(home)
            shutil.rmtree(scratch, ignore_errors=True)
    verdict = ("PASS" if rc == 0 else "FAIL" if rc == 1 else "ERROR" if rc == 2
               else "NOTHING ADMITTED" if args.package else "PREMISE FALSE")
    lines = [f"{verdict} (exit {rc}) session {sid}"] + [f"  - {r}" for r in reasons]
    with open(os.path.join(args.evidence, "verdict.txt"), "w") as fh:
        fh.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"evidence: {args.evidence}")
    return rc


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--plugin", help="a v2 plugin package folder to load instead of the probe's own")
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--evidence")
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--package", help="a built planning package (packages/opencode) to load")
    ap.add_argument("--plan", help="with --package: the plan whose run it continues")
    args = ap.parse_args(argv)
    if bool(args.package) != bool(args.plan) or (args.package and args.plugin):
        ap.error("--package and --plan go together, and not with --plugin")
    if not args.evidence:
        args.evidence = os.path.join(REPO, "evidence", "opencode-idle-probe",
                                     datetime.date.today().isoformat(),
                                     "continue" if args.package else "idle")
    bar.exit_on_signals()
    return run_case(args)


if __name__ == "__main__":
    sys.exit(main())
